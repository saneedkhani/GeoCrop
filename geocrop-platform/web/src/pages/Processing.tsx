import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, type ReactNode } from "react";
import { Link, useLocation, useParams } from "react-router-dom";
import { api, type Job } from "../api/client";
import Icon from "../components/Icon";
import { clock, duration, useNow } from "../api/time";

const label: Record<string, string> = { queued: "Queued", running: "Processing", done: "Complete", failed: "Failed" };

export function useJob(jobId: string | undefined) {
  const qc = useQueryClient();
  const query = useQuery({
    queryKey: ["job", jobId],
    queryFn: () => api<Job>(`/jobs/${jobId}`),
    enabled: !!jobId,
    refetchInterval: (q) => (q.state.data && ["done", "failed"].includes(q.state.data.status) ? false : 1500),
  });

  const job = query.data;
  useEffect(() => {
    if (job?.status === "done") {
      ["layers", "sources", "aois", "fields", "stats"].forEach((k) => qc.invalidateQueries({ queryKey: [k] }));
    }
  }, [job?.status, qc]);
  return query;
}

export const jobTitle = (job?: Job) =>
  job?.status === "done" ? "Analysis complete" : job?.status === "failed" ? "Analysis stopped" : "Analysing your imagery";

export default function Processing() {
  const { jobId } = useParams();
  const { data: job } = useJob(jobId);
  const uploadMs = (useLocation().state as { uploadMs?: number } | null)?.uploadMs;
  return (
    <div className="page-center">
      <span className="icon-tile"><Icon name="activity" size={22} /></span>
      <h1>{jobTitle(job)}</h1>
      <p>{job?.message ?? "Preparing…"}</p>
      <JobProgress jobId={jobId!} uploadMs={uploadMs} actions={<>
        <Link to="/map" className="btn-primary">View on Live Map</Link>
        <Link to="/analyze" className="btn-secondary">Analyze another image</Link>
      </>} />
    </div>
  );
}

/** Live progress of one processing job. Used by the Processing page and the Live Map pop-up. */
/** `title`: shown above the badge (job list). `collapsible`: steps in a fold-out. `paused`: stop the live timer
 *  (e.g. while the pop-up is hidden); polling of the job continues so finished results still appear. */
export function JobProgress({ jobId, uploadMs, actions, title, collapsible = false, defaultOpen = true, paused = false }: {
  jobId: string; uploadMs?: number; actions?: ReactNode; title?: string; collapsible?: boolean; defaultOpen?: boolean; paused?: boolean;
}) {
  const { data: job, error } = useJob(jobId);
  const finished = !!job && ["done", "failed"].includes(job.status);
  const now = useNow(!!job && !finished && !paused);
  const t = (iso?: string | null) => (iso ? Date.parse(iso) : NaN);
  const totalMs = job ? (finished && job.finished_at ? t(job.finished_at) : now) - t(job.created_at) : 0;
  const tone = job?.status === "done" ? "" : job?.status === "failed" ? "danger" : "warn";
  return (
    <div className={`card upload-card${title ? " job-card" : ""}`}>
      {title && <div className="job-card-title" title={title}>{title}</div>}
      {error && <div className="alert error">{(error as Error).message}</div>}
      {job && (
        <>
          <div className="sub-panel-head">
            <span className={`badge ${tone}`}>{label[job.status] ?? job.status}</span>
            <span className="small faint">{Math.round(job.progress * 100)}%</span>
          </div>
          <div className="progress"><div style={{ width: `${job.progress * 100}%` }} /></div>
          <div className="job-timer" aria-live="off">
            <span className="icon-inline"><Icon name="activity" size={14} /></span>
            {finished ? <>Processing time <strong>{duration(totalMs)}</strong></> : <>Elapsed <strong>{clock(totalMs)}</strong></>}
            {uploadMs !== undefined && <span className="faint">Upload {duration(uploadMs)}</span>}
            {finished && uploadMs !== undefined && <span className="faint">Total {duration(uploadMs + totalMs)}</span>}
          </div>
          {collapsible ? (
            <details className="job-steps" open={defaultOpen}>
              <summary>Steps</summary>
              <ol className="steps-list">
                {job.steps.map((st) => ({ ...st, status: job.status === "failed" && st.status === "running" ? "failed" as const : st.status })).map((s) => (
                  <li key={s.name} className={`step-row ${s.status}`}>
                    <span className="step-icon">{s.status === "done" ? <Icon name="check" size={13} /> : s.status === "failed" ? <Icon name="x" size={13} /> : null}</span>
                    {s.name}
                    <span className="state">
                      {s.started_at && s.finished_at && s.status !== "skipped" && t(s.finished_at) - t(s.started_at) >= 50
                        ? `${duration(t(s.finished_at) - t(s.started_at))} · ` : ""}
                      {s.status === "running" && s.started_at ? `${clock(now - t(s.started_at))} · ` : ""}
                      {s.status}
                    </span>
                  </li>
                ))}
              </ol>
            </details>
          ) : (
          <ol className="steps-list">
            {job.steps.map((st) => ({ ...st, status: job.status === "failed" && st.status === "running" ? "failed" as const : st.status })).map((s) => (
              <li key={s.name} className={`step-row ${s.status}`}>
                <span className="step-icon">{s.status === "done" ? <Icon name="check" size={13} /> : s.status === "failed" ? <Icon name="x" size={13} /> : null}</span>
                {s.name}
                <span className="state">
                  {s.started_at && s.finished_at && s.status !== "skipped" && t(s.finished_at) - t(s.started_at) >= 50
                    ? `${duration(t(s.finished_at) - t(s.started_at))} · ` : ""}
                  {s.status === "running" && s.started_at ? `${clock(now - t(s.started_at))} · ` : ""}
                  {s.status}
                </span>
              </li>
            ))}
          </ol>
          )}
          {job.error && <div className="alert error">{job.error}</div>}
          {actions && <div className="two-inputs">{actions}</div>}
        </>
      )}
    </div>
  );
}
