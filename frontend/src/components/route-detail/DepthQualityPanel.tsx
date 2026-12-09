import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { depthEvaluationReportUrl, getDepthEvaluation, runDepthEvaluation } from "../../api/depthEvaluation";
import type { DepthEvaluationStatus } from "../../api/depthEvaluation";
import { FailureReason } from "../FailureReason";
import { stuckWarning } from "../../utils/stuckWork";

const STATUS_LABEL: Record<DepthEvaluationStatus, string> = {
  not_run: "Not run",
  waiting_for_upload: "Waiting for upload",
  pending: "Queued",
  running: "Evaluating…",
  done: "Done",
  failed: "Failed",
};

const smallCaps: React.CSSProperties = {
  fontSize: "9px",
  fontFamily: "var(--font-mono)",
  color: "var(--text-muted)",
  textTransform: "uppercase",
  letterSpacing: "0.08em",
  fontWeight: 600,
};

const cell: React.CSSProperties = { padding: "4px 10px", borderBottom: "1px solid var(--border-subtle)", textAlign: "right", whiteSpace: "nowrap" };

// these format the table's numbers; "–" when a value could not be measured
const pct = (v: number | null, signed = false) => (v === null || v === undefined ? "–" : `${signed && v > 0 ? "+" : ""}${Math.round(v * 100)}%`);
const pct1 = (v: number | null) => (v === null || v === undefined ? "–" : `${(v * 100).toFixed(1)}%`);

function timeAgo(iso: string | null): string {
  if (!iso) return "";
  const minutes = Math.round((Date.now() - new Date(iso).getTime()) / 60000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  if (minutes < 60 * 24) return `${Math.round(minutes / 60)} h ago`;
  return new Date(iso).toLocaleDateString();
}

// this panel runs the depth accuracy check for a route and shows its results (CS4273_S4_Ticket 10)
export function DepthQualityPanel({ routeId }: { routeId: string }) {
  const queryClient = useQueryClient();
  const { data: evaluation } = useQuery({
    queryKey: ["depth-evaluation", routeId],
    queryFn: () => getDepthEvaluation(routeId),
    // poll while an evaluation is queued or running, otherwise only refresh occasionally
    refetchInterval: (query) => (["pending", "running"].includes(query.state.data?.status ?? "") ? 5000 : 60000),
  });
  const run = useMutation({
    mutationFn: () => runDepthEvaluation(routeId),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["depth-evaluation", routeId] }),
    meta: { errorTitle: "Could not start the depth evaluation" },
  });

  const status = evaluation?.status ?? "not_run";
  const busy = status === "pending" || status === "running";
  const canRun = status === "not_run" || status === "done" || status === "failed";
  const hasResults = (evaluation?.keyFindings.length ?? 0) > 0 || (evaluation?.byPlace.length ?? 0) > 0;
  // a queued evaluation nobody picks up usually means depth_eval_worker is not running
  const stuck = stuckWarning({ queued: status === "pending", sinceIso: evaluation?.requestedAt, worker: "depth_eval_worker", what: "depth evaluation" });

  return (
    <section
      aria-label="Depth quality"
      style={{ marginTop: "var(--space-4)", border: "1px solid var(--border-subtle)", backgroundColor: "var(--bg-surface)", padding: "var(--space-4)", display: "flex", flexDirection: "column", gap: "var(--space-3)" }}
    >
      {/* header: title, status, run button */}
      <div style={{ display: "flex", alignItems: "center", gap: "var(--space-3)", flexWrap: "wrap" }}>
        <span style={smallCaps}>Depth quality</span>
        <span
          style={{ fontSize: "9px", fontWeight: 700, fontFamily: "var(--font-mono)", textTransform: "uppercase", letterSpacing: "0.07em", padding: "2px 6px", border: "1px solid var(--border-subtle)", color: status === "failed" ? "var(--accent-alert)" : status === "done" ? "var(--accent-go)" : "var(--text-secondary)" }}
        >
          {STATUS_LABEL[status] ?? status}
        </span>
        {status === "done" && evaluation?.finishedAt && (
          <span style={{ fontFamily: "var(--font-mono)", fontSize: "10px", color: "var(--text-muted)" }}>{timeAgo(evaluation.finishedAt)}</span>
        )}
        {canRun && (
          <button
            type="button"
            onClick={() => run.mutate()}
            disabled={run.isPending}
            title="Run the depth model on sample frames from every scenario in this route and check its results (about 5–10 minutes)"
            style={{ marginLeft: "auto", background: status === "not_run" ? "var(--text-primary)" : "none", color: status === "not_run" ? "var(--bg-surface)" : "var(--text-secondary)", border: "1px solid var(--border-subtle)", padding: "3px 10px", cursor: run.isPending ? "default" : "pointer", fontFamily: "var(--font-mono)", fontSize: "10px" }}
          >
            {run.isPending ? "Queueing…" : status === "not_run" ? "Evaluate depth" : "↻ Re-run"}
          </button>
        )}
      </div>

      {/* what the check is, before the first run */}
      {status === "not_run" && (
        <div style={{ fontSize: "11px", fontFamily: "var(--font-mono)", color: "var(--text-muted)", lineHeight: 1.5 }}>
          Checks how accurate and consistent the depth model is on this route: distance scale, flicker between frames and front vs wide camera, per scenario (day/night, intersection type, stopped/moving). Takes about 5–10 minutes.
        </div>
      )}
      {status === "waiting_for_upload" && (
        <div style={{ fontSize: "11px", fontFamily: "var(--font-mono)", color: "var(--text-muted)" }}>Available once the route finishes uploading.</div>
      )}
      {busy && (
        <div style={{ fontSize: "11px", fontFamily: "var(--font-mono)", color: "var(--text-muted)" }}>
          {status === "running"
            ? `Running the depth model on sample frames… started ${timeAgo(evaluation?.startedAt ?? null)}. This takes about 5–10 minutes.`
            : "Queued: the depth evaluation worker will start shortly."}
          {hasResults && " The results below are from the previous run."}
        </div>
      )}
      {stuck && <FailureReason text={stuck} tone="warning" variant="block" />}
      {status === "failed" && evaluation?.error && <FailureReason text={evaluation.error} variant="block" />}

      {/* results: key findings, table by place, link to the full report */}
      {hasResults && evaluation && (
        <>
          <ul style={{ margin: 0, paddingLeft: "18px", display: "flex", flexDirection: "column", gap: "4px", fontSize: "12px", lineHeight: 1.45, color: "var(--text-primary)" }}>
            {evaluation.keyFindings.map((finding) => (
              <li key={finding}>{finding}</li>
            ))}
          </ul>
          {evaluation.byPlace.length > 0 && (
            <div style={{ overflowX: "auto" }}>
              <table style={{ borderCollapse: "collapse", fontFamily: "var(--font-mono)", fontSize: "11px", color: "var(--text-secondary)" }}>
                <thead>
                  <tr style={{ ...smallCaps, textAlign: "right" }}>
                    <th style={{ ...cell, textAlign: "left" }}>Place</th>
                    <th style={cell} title="Frames checked">Frames</th>
                    <th style={cell} title={`How much too far (+) or too near (−) distances are, assuming the camera is ${evaluation.cameraHeightM ?? 1.22} m above the road`}>Distance error</th>
                    <th style={cell} title="How much the road depth changes between frames 50 ms apart">Flicker</th>
                    <th style={cell} title="How far apart the wide and front cameras' depths are for the same points">Front vs wide</th>
                    <th style={cell} title="Share of pixels with a valid depth">Usable</th>
                    <th style={cell} title="Frames whose depth looks wrong on its own (see the full report)">Problems</th>
                  </tr>
                </thead>
                <tbody>
                  {evaluation.byPlace.map((row) => (
                    <tr key={row.group ?? ""}>
                      <td style={{ ...cell, textAlign: "left", color: "var(--text-primary)" }}>{row.group}</td>
                      <td style={cell}>{row.frames ?? "–"}</td>
                      <td style={{ ...cell, color: row.scaleError !== null && Math.abs(row.scaleError) > 0.25 ? "var(--accent-caution)" : undefined }}>{pct(row.scaleError, true)}</td>
                      <td style={cell}>{pct1(row.flicker)}</td>
                      <td style={cell}>{row.frontVsWide === null ? "–" : pct(Math.exp(row.frontVsWide) - 1)}</td>
                      <td style={cell}>{pct(row.usablePixels)}</td>
                      <td style={{ ...cell, color: (row.problemFrames ?? 0) > 0 ? "var(--accent-caution)" : undefined }}>{row.problemFrames ?? "–"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <div style={{ display: "flex", gap: "var(--space-3)", flexWrap: "wrap", alignItems: "center", fontFamily: "var(--font-mono)", fontSize: "10px", color: "var(--text-muted)" }}>
            <span>
              {evaluation.frontFrames} front + {evaluation.wideFrames} wide frames · {evaluation.problemFrames} problem frame{evaluation.problemFrames === 1 ? "" : "s"}
            </span>
            {evaluation.reportAvailable && (
              <a href={depthEvaluationReportUrl(routeId)} target="_blank" rel="noreferrer" style={{ color: "var(--text-primary)" }}>
                Open full report with pictures ↗
              </a>
            )}
          </div>
        </>
      )}
    </section>
  );
}
