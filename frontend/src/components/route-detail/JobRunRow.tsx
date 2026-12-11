import { useMutation, useQueryClient, useQuery } from "@tanstack/react-query";
import type { JobRun } from "../../api/types";
import { formatCamera, formatRelativeTime } from "../../utils/formatters";
import { listJobDefinitions } from "../../api/job_definitions";
import { listJobSegmentsForRoute } from "../../api/job_segment_run";
import { resumeJobRun, listJobRunsForRoute } from "../../api/job_runs";
import { STATUS_COLOR, STATUS_LABEL } from "../../utils/jobSegmentRunConfig";
import { ExportJobRunButton } from "./ExportJobRunButton";
import { DeleteJobRunButton } from "./DeleteJobRunButton";
import { RequeueJobRunButton } from "./RequeueJobRunButton";
import { FailureReason } from "../FailureReason";
import { JobProgressEstimate } from "./JobProgressEstimate";
import { JobLoadingIndicator } from "./JobLoadingIndicator";

export function JobRunRow({ jobRun, exportIntersectionTypes }: { jobRun: JobRun; exportIntersectionTypes?: string[] | null }) {
  const color = STATUS_COLOR[jobRun.status as keyof typeof STATUS_COLOR] ?? "var(--text-secondary)";
  const label = STATUS_LABEL[jobRun.status as keyof typeof STATUS_LABEL] ?? jobRun.status;
  const isActive = jobRun.status === "queued" || jobRun.status === "running";

  const queryClient = useQueryClient();
  const segmentQuery = useQuery({queryKey: ["job-segments", jobRun.routeId], queryFn: () => listJobSegmentsForRoute(jobRun.routeId), refetchInterval: 3000});
  const segments = (segmentQuery.data ?? []).filter(s => s.jobRunNum === jobRun.jobRunNum && s.jobDefId === jobRun.jobDefId && s.camera === jobRun.camera);
  const succeeded = segments.filter(s => s.status === "succeeded").length;
  const failed = segments.filter(s => s.status === "failed").length;
  const running = segments.filter(s => s.status === "running").length;
  const queued = segments.filter(s => s.status === "queued").length;
  const cancelled = segments.filter(s => s.status === "cancelled").length;
  const total = segments.length;
  const resume = useMutation({mutationFn: () => resumeJobRun(jobRun), onSuccess: (updated) => {
    queryClient.setQueryData<JobRun[]>(["jobRuns", jobRun.routeId], old => old?.map(j => j.jobRunNum === updated.jobRunNum && j.jobDefId === updated.jobDefId && j.camera === updated.camera ? updated : j));
    void queryClient.invalidateQueries({queryKey: ["jobRuns", jobRun.routeId]});
    void queryClient.invalidateQueries({queryKey: ["job-segments", jobRun.routeId]});
  }});
  const { data: jobDefs = [] } = useQuery({
    queryKey: ["job-definitions"],
    queryFn: listJobDefinitions,
  });
  const defName = jobDefs.find((d) => d.id === jobRun.jobDefId)?.name ?? `def ${jobRun.jobDefId}`;
  const { data: routeRuns = [] } = useQuery({
    queryKey: ["depth-companions", jobRun.routeId],
    queryFn: () => listJobRunsForRoute(jobRun.routeId),
    refetchInterval: 5000,
  });
  const depthRun = routeRuns.filter((run) => run.status === "succeeded" && run.camera === jobRun.camera &&
    jobDefs.find((definition) => definition.id === run.jobDefId)?.type === "depth")
    .sort((a, b) => (b.finishedAt ?? "").localeCompare(a.finishedAt ?? ""))[0];
  const supportsDepth = jobDefs.find((definition) => definition.id === jobRun.jobDefId)?.type === "object_detection";

  return (
    <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: "var(--space-3)", padding: "calc(var(--space-2) + 1px) var(--space-3)", backgroundColor: "var(--bg-on-inverse-subtle)", border: "1px solid var(--border-on-inverse-faint)" }}>
      <DeleteJobRunButton
        routeId={jobRun.routeId}
        jobDefId={jobRun.jobDefId}
        jobRunNum={jobRun.jobRunNum}
        camera={jobRun.camera}
        status={jobRun.status}
      />
      <div style={{ display: "flex", alignItems: "center", gap: "6px", minWidth: "100px" }}>
        {isActive && <span style={{ width: "5px", height: "5px", borderRadius: "50%", backgroundColor: color, flexShrink: 0 }} />}
        <span style={{ fontSize: "10px", fontWeight: 700, color, letterSpacing: "0.07em", textTransform: "uppercase", fontFamily: "var(--font-mono)" }}>
          {label}
        </span>
      </div>
      <span style={{ fontSize: "10px", fontFamily: "var(--font-mono)", color: "var(--text-on-inverse-muted)" }}>
        job #{jobRun.jobRunNum} · {defName} · {formatCamera(jobRun.camera)}
      </span>
      <span style={{ fontSize: "10px", fontFamily: "var(--font-mono)", color: "var(--text-on-inverse-dim)", marginLeft: "auto" }}>
        {isActive ? `queued ${formatRelativeTime(jobRun.queuedAt)}` : formatRelativeTime(jobRun.finishedAt)}
      </span>
      {jobRun.error && (
        // A succeeded run can still carry a warning, e.g. "2 of 10 segments failed"
        <FailureReason text={jobRun.error} tone={jobRun.status === "failed" ? "alert" : "warning"} dark maxWidth="220px" />
      )}
      <div style={{flexBasis: "100%", fontSize: "12px"}}>
        {total > 0 && <JobProgressEstimate key={`${jobRun.routeId}:${jobRun.jobDefId}:${jobRun.jobRunNum}:${jobRun.camera}:${jobRun.startedAt}:${jobRun.queuedAt}`}
          succeeded={succeeded} total={total} failed={failed} cancelled={cancelled}
          status={jobRun.status} unavailable={segmentQuery.isError || segmentQuery.isPending} />}
        {segmentQuery.isError ? <span role="alert">Unable to refresh job progress</span> : total ? <>
          <div>{succeeded + failed + cancelled} / {total} processed</div>
          <div role="progressbar" aria-label="Successfully processed segments" aria-valuemin={0} aria-valuenow={succeeded} aria-valuemax={total} style={{display: "flex", height: "10px", background: "#525252", borderRadius: "5px", overflow: "hidden", margin: "6px 0"}}>
            {[[succeeded,"#16a34a"],[failed,"#dc2626"],[cancelled,"#a1a1aa"]].map(([count, color]) => <div key={String(color)} style={{width: `${100 * Number(count) / total}%`, background: String(color)}} />)}
          </div>
          <div>{succeeded} completed · {running} running · {queued} queued · {failed} failed · {cancelled} cancelled</div>
          {segments.filter(s => s.status === "failed" || s.error).map(s => <details key={s.segmentId} style={{marginTop: "6px"}}><summary>Segment {s.segmentId} — {s.status === "failed" ? "Failed" : "Previous error"}</summary><p>{s.error || "No error recorded. See cvat_worker logs."}</p></details>)}
        </> : isActive ? <JobLoadingIndicator message={jobRun.jobRunNum < 0 ? "Starting job run…" : jobRun.status === "queued" ? "Job queued — waiting for the worker…" : "Loading job progress…"} /> : <div>No segment progress available.</div>}
        {!isActive && (jobRun.status === "failed" || (jobRun.status === "succeeded" && failed > 0)) && <button disabled={resume.isPending} onClick={() => resume.mutate()} style={{marginTop: "8px", padding: "8px 14px", cursor: "pointer"}}>{resume.isPending ? "Resuming…" : "Resume Job"}</button>}
        {resume.error && <p role="alert">{resume.error.message}</p>}
      </div>
      {jobRun.status === "cancelled" && (
        <RequeueJobRunButton
          routeId={jobRun.routeId}
          jobDefId={jobRun.jobDefId}
          jobRunNum={jobRun.jobRunNum}
          camera={jobRun.camera}
        />
      )}
      <ExportJobRunButton
        routeId={jobRun.routeId}
        jobDefId={jobRun.jobDefId}
        jobRunNum={jobRun.jobRunNum}
        camera={jobRun.camera}
        jobSucceeded={jobRun.status === "succeeded"}
        intersectionTypes={exportIntersectionTypes}
      />
      {supportsDepth && depthRun && jobRun.status === "succeeded" && <ExportJobRunButton
        routeId={jobRun.routeId} jobDefId={jobRun.jobDefId} jobRunNum={jobRun.jobRunNum}
        camera={jobRun.camera} jobSucceeded={true}
        companionDepth={{ jobDefId: depthRun.jobDefId, jobRunNum: depthRun.jobRunNum, camera: depthRun.camera }}
        intersectionTypes={exportIntersectionTypes}
      />}
    </div>
  );
}
