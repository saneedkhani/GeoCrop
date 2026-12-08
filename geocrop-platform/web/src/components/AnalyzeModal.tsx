import { useQueries } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { api, type Job } from "../api/client";
import { AnalyzeForm } from "../pages/Analyze";
import { JobProgress } from "../pages/Processing";
import Icon from "./Icon";

type Props = {
  open: boolean;
  onClose: () => void;
  /** A job was started (upload or re-analysis). */
  onStarted?: (jobId: string) => void;
  /** An analysis finished successfully (its layers can now be shown). Called once per job. */
  onJobDone?: (jobId: string) => void;
  /** "View on Live Map": close the pop-up and show the new results. */
  onViewResults: () => void;
};

type Tracked = { id: string; name: string; uploadMs?: number };
const FINISHED = ["done", "failed"];

/** Analyze Imagery as a pop-up over the Live Map. Every analysis started here stays in a job list with its own
 *  progress, steps and timer, so several uploads can run and be followed from one tab.
 *  Closing only hides the pop-up: jobs keep running on the server and keep their state here. */
export default function AnalyzeModal({ open, onClose, onStarted, onJobDone, onViewResults }: Props) {
  const [jobs, setJobs] = useState<Tracked[]>([]);
  const [showForm, setShowForm] = useState(true);

  // Status of every tracked job for the header, read from the job cards' cache (no extra requests).
  const statuses = useQueries({
    queries: jobs.map((j) => ({
      queryKey: ["job", j.id],
      queryFn: () => api<Job>(`/jobs/${j.id}`),
      enabled: false, // read-only: the job cards do the polling, this only reads their cached results
    })),
  });
  const running = statuses.filter((q) => !q.data || !FINISHED.includes(q.data.status)).length;
  const reported = useRef(new Set<string>());
  const doneKey = statuses.map((q, i) => (q.data?.status === "done" ? jobs[i]?.id : "")).join(",");
  useEffect(() => {
    statuses.forEach((q, i) => {
      const id = jobs[i]?.id;
      if (id && q.data?.status === "done" && !reported.current.has(id)) { reported.current.add(id); onJobDone?.(id); }
    });
  }, [doneKey]); // eslint-disable-line react-hooks/exhaustive-deps
  const finished = jobs.length - running;

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  const started = (id: string, uploadMs?: number, name?: string) => {
    setJobs((list) => [{ id, uploadMs, name: name || "Analysis" }, ...list]);
    setShowForm(false);
    onStarted?.(id);
  };
  const clearFinished = () => setJobs((list) => list.filter((_, i) => !statuses[i]?.data || !FINISHED.includes(statuses[i].data!.status)));

  const listView = jobs.length > 0 && !showForm;
  const title = listView ? (running ? "Analysing your imagery" : "Analysis complete") : "Process Satellite Data";
  const subtitle = listView
    ? `${running} running · ${finished} finished. Each analysis has its own timer; you can start another at any time.`
    : "Upload raw Sentinel-2 imagery to map cropland and classify crops. Results appear on the live map as soon as each model finishes.";

  return (
    <div className="modal-backdrop" hidden={!open} onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="modal" role="dialog" aria-modal="true" aria-labelledby="analyze-title">
        <div className="modal-head">
          <span className="icon-tile"><Icon name={listView ? "activity" : "upload"} size={20} /></span>
          <div>
            <h2 id="analyze-title">{title}</h2>
            <p className="small muted">{subtitle}</p>
          </div>
          <button className="modal-close" aria-label="Close" onClick={onClose}><Icon name="x" size={18} /></button>
        </div>
        <div className="modal-body">
          {jobs.length > 0 && showForm && (
            <div className="job-banner">
              <Icon name="activity" size={16} />
              <span>{running} running · {finished} finished</span>
              <button className="btn-link" onClick={() => setShowForm(false)}>Show progress</button>
            </div>
          )}

          {listView ? (
            <>
              <div className="job-list">
                {jobs.map((j, i) => (
                  <JobProgress key={j.id} jobId={j.id} uploadMs={j.uploadMs} title={j.name}
                    collapsible defaultOpen={i === 0} paused={!open} />
                ))}
              </div>
              <div className="job-actions">
                <button className="btn-primary" onClick={onViewResults}>View on Live Map</button>
                <button className="btn-secondary" onClick={() => setShowForm(true)}>Analyze another image</button>
                {finished > 0 && <button className="btn-link" onClick={clearFinished}>Clear finished</button>}
              </div>
            </>
          ) : (
            <AnalyzeForm onStarted={started} />
          )}
        </div>
      </div>
    </div>
  );
}
