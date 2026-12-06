"""Parallel block processing for the models.

Every model reads the image block by block (512 x 512). This module runs those blocks in parallel:

* data parallelism (step 4): a pool of worker threads predicts several blocks at once. PyTorch and NumPy release
  the Python GIL while they compute, so the threads run on separate cores;
* pipeline parallelism (step 5): a reader thread loads the next blocks from disk while the workers compute,
  and finished blocks are written back in order;
* small inference batches (step 3): 2,000 pixels per forward pass fit the CPU cache;
* no oversubscription (step 8): workers x PyTorch threads never exceeds the physical cores;
* shared features (step 7): the 77-band features prepared for cropland are kept, so crop type does not read
  the image and fill missing months a second time.

Each part has a setting (environment variable) so its effect can be measured on its own.
"""
from __future__ import annotations

import os
import queue
import threading
from collections import deque
from concurrent.futures import ThreadPoolExecutor

import rasterio


def _env(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def physical_cores() -> int:
    try:
        cores = set()
        with open("/proc/cpuinfo") as f:
            phys = core = None
            for line in f:
                if line.startswith("physical id"):
                    phys = line.split(":")[1].strip()
                elif line.startswith("core id"):
                    core = line.split(":")[1].strip()
                    cores.add((phys, core))
        return len(cores) or os.cpu_count() or 1
    except OSError:
        return os.cpu_count() or 1


BATCH = _env("GEOCROP_INFER_BATCH", 2000)
WORKERS = _env("GEOCROP_INFER_WORKERS", physical_cores())
PIPELINE = _env("GEOCROP_PIPELINE", 1)
SHARE_FEATURES = _env("GEOCROP_SHARE_FEATURES", 1)


def configure_torch() -> None:
    """Workers x PyTorch threads <= physical cores (concurrent jobs share the cores)."""
    import torch
    jobs = max(1, _env("GEOCROP_CONCURRENT_JOBS", 1))
    threads = _env("GEOCROP_TORCH_THREADS", max(1, physical_cores() // (WORKERS * jobs)))
    if torch.get_num_threads() != threads:
        torch.set_num_threads(threads)


def map_blocks(path: str, windows, compute, write, progress=None, read: bool = True) -> None:
    """compute(window, data) runs in WORKERS threads; write(window, result) runs here, in block order.

    data is the block read from `path` (or None when read=False). With PIPELINE, a reader thread
    reads ahead of the workers."""
    windows = list(windows)
    n = len(windows)
    done = 0
    pending: deque = deque()

    def items():
        if not read:
            for w in windows:
                yield w, None
        elif PIPELINE:
            q: queue.Queue = queue.Queue(maxsize=max(2, 2 * WORKERS))

            def reader():
                try:
                    with rasterio.open(path) as src:
                        for w in windows:
                            q.put((w, src.read(window=w)))
                except Exception as e:  # handed to the main thread
                    q.put(e)
                q.put(None)
            threading.Thread(target=reader, daemon=True).start()
            while (item := q.get()) is not None:
                if isinstance(item, Exception):
                    raise item
                yield item
        else:
            with rasterio.open(path) as src:
                for w in windows:
                    yield w, src.read(window=w)

    def flush(limit: int) -> None:
        nonlocal done
        while pending and (len(pending) > limit or pending[0][1].done()):
            w, fut = pending.popleft()
            write(w, fut.result())
            done += 1
            if progress:
                progress(done / n, done, n)

    with ThreadPoolExecutor(max(1, WORKERS)) as pool:
        for w, data in items():
            pending.append((w, pool.submit(compute, w, data)))
            flush(2 * max(1, WORKERS))
        flush(0)


class FeatureCache:
    """Per-image cache of prepared features: {window key: (features (n, 77), usable mask (h*w,))}."""

    def __init__(self):
        self.path, self.blocks, self.lock = None, {}, threading.Lock()

    @staticmethod
    def key(w) -> tuple:
        return int(w.col_off), int(w.row_off), int(w.width), int(w.height)

    def put(self, path: str, w, value) -> None:
        if not SHARE_FEATURES:
            return
        with self.lock:
            if path != self.path:
                self.path, self.blocks = path, {}
            self.blocks[self.key(w)] = value

    def get(self, path: str, w):
        if not SHARE_FEATURES or path != self.path:
            return None
        return self.blocks.get(self.key(w))

    def has_image(self, path: str) -> bool:
        return bool(SHARE_FEATURES) and path == self.path and bool(self.blocks)

    def clear(self) -> None:
        with self.lock:
            self.path, self.blocks = None, {}


FEATURES = FeatureCache()
