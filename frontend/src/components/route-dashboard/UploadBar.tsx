import { ImportProgress } from "../ImportProgress";
import type { Route, JobRun, Segment } from "../../api/types";
import { Pip } from "./Pip";

export function UploadBar({ route, segments, jobRuns, unavailable }: { route: Route; segments: Segment[]; jobRuns: JobRun[]; unavailable?: boolean }) {
  const uploading = segments.filter(
    (s) => s.status === "uploading" || s.status === "downloading"
  ).length;
  const failed = segments.filter((s) => s.status === "failed").length;

  const activeJobs = jobRuns.filter((r) => r.status === "queued" || r.status === "running").length;
  const succeededJobs = jobRuns.filter((r) => r.status === "succeeded").length;
  const failedJobs = jobRuns.filter((r) => r.status === "failed").length;

  return (
    <div>
      <ImportProgress route={route} segments={segments} unavailable={unavailable} compact />

      <div style={{ display: "flex", gap: "var(--space-4)", marginTop: "6px", flexWrap: "wrap" }}>
        {(uploading > 0 || failed > 0) && (
          <>
            {uploading > 0 && <Pip color="var(--accent-caution)" label={`${uploading} uploading`} />}
            {failed > 0 && <Pip color="var(--accent-alert)" label={`${failed} failed`} />}
          </>
        )}
        {jobRuns.length > 0 && (
          <>
            {activeJobs > 0 && <Pip color="var(--accent-caution)" label={`${activeJobs} job${activeJobs > 1 ? "s" : ""} running`} />}
            {succeededJobs > 0 && <Pip color="var(--accent-go)" label={`${succeededJobs} job${succeededJobs > 1 ? "s" : ""} done`} />}
            {failedJobs > 0 && <Pip color="var(--accent-alert)" label={`${failedJobs} job${failedJobs > 1 ? "s" : ""} failed`} />}
          </>
        )}
      </div>
    </div>
  );
}
