import type { Route, Segment } from "../api/types";
import { useImportProgress } from "../hooks/useImportProgress";
import { formatImportTime, importIdentity } from "../utils/importProgress";

interface Props { route: Route; segments: Segment[]; dark?: boolean; compact?: boolean; unavailable?: boolean }

// Remount the observer when a route is deleted/re-imported or navigation changes its identity.
export function ImportProgress(props: Props) {
  return <Progress key={importIdentity(props.route)} {...props} />;
}

function Progress({ route, segments, dark = false, compact = false, unavailable = false }: Props) {
  const p = useImportProgress(route, segments, unavailable);
  const color = p.failed.length || route.status === "failed" ? "var(--accent-alert)" : p.complete ? "var(--accent-go)" : "var(--accent-caution)";
  return (
    <div style={{ fontFamily: "var(--font-mono)", fontSize: "11px", color: dark ? "var(--text-on-inverse-secondary)" : "var(--text-secondary)" }}>
      <div style={{ display: "flex", justifyContent: "space-between", gap: "12px", marginBottom: "8px" }}>
        <span>Route import · {p.complete ? "Confirmed" : "Estimated"}</span>
        <strong style={{ color, fontSize: "var(--text-sm)" }}>{p.percent.toFixed(1)}%</strong>
      </div>
      <div role="progressbar" aria-label="Route import" aria-valuemin={0} aria-valuemax={100}
        aria-valuenow={Number(p.percent.toFixed(1))} aria-valuetext={`${p.percent.toFixed(1)} percent ${p.complete ? "confirmed" : "estimated"}. ${p.stage}`}
        style={{ height: "7px", background: dark ? "var(--bg-on-inverse-hover)" : "var(--bg-elevated)", overflow: "hidden", borderRadius: "4px" }}>
        <div className="import-progress-fill" style={{ height: "100%", width: `${p.percent}%`, background: color }} />
      </div>
      <p role="status" style={{ margin: "8px 0 4px" }}>{unavailable ? "Status unavailable — estimate paused; reconnecting…" : `Confirmed status: ${p.stage}`}</p>
      <div>Confirmed uploads: {p.uploaded} / {p.total || "unknown"} segments</div>
      <div style={{ display: "flex", gap: "12px", flexWrap: "wrap", marginTop: "6px" }}>
        <span>Elapsed: {p.elapsedMs === null ? "Not recorded" : formatImportTime(p.elapsedMs)}</span>
        <span>Estimated remaining: {unavailable ? "Not available" : p.overdue && p.remainingMs !== null && !p.complete ? "Recalculating…" : formatImportTime(p.remainingMs)}</span>
      </div>
      {!compact && !p.complete && <p style={{ margin: "6px 0", opacity: 0.8 }}>Percentage and remaining time are estimates based on {p.learned ? "observed average processing times" : "initial timing assumptions, refined as segments finish"}. Only backend statuses confirm completed stages.</p>}
      {p.failed.length > 0 && !compact && <details style={{ marginTop: "8px", color }}>
        <summary>Failed segment details ({p.failed.length})</summary>
        <ul>{p.failed.map((s) => <li key={s.segmentId} style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>Segment {s.index}: {s.error || "No error details were returned. Check the worker logs before retrying."}</li>)}</ul>
      </details>}
    </div>
  );
}
