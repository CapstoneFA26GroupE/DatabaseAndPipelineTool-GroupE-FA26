import { useEffect, useState } from "react";
import { estimateJobFinish, jobCompletionPercent, observeJobTiming } from "../../utils/jobProgress";
import { formatImportTime } from "../../utils/importProgress";

interface Props {
  succeeded: number;
  total: number;
  failed: number;
  cancelled: number;
  status: string;
  unavailable: boolean;
}

export function JobProgressEstimate({ succeeded, total, failed, cancelled, status, unavailable }: Props) {
  const [clock, setClock] = useState(() => {
    const now = Date.now();
    return { now, timing: { observedAt: now, initialSucceeded: succeeded, succeeded, lastCompletion: now } };
  });
  useEffect(() => {
    function tick() {
      const now = Date.now();
      setClock((previous) => ({ now, timing: unavailable ? previous.timing : observeJobTiming(previous.timing, succeeded, now) }));
    }
    tick();
    const timer = window.setInterval(tick, 1000);
    return () => window.clearInterval(timer);
  }, [succeeded, unavailable]);
  const finish = estimateJobFinish(clock.timing, total, failed, cancelled, status);
  let message = "Estimating after the next segment completes…";
  if (!total) message = "Waiting for segment records…";
  else if (status === "queued") message = "Waiting for the worker to start";
  else if (status === "failed" || failed || cancelled || status === "cancelled") message = "Unavailable — failed or cancelled segments require attention";
  else if (status === "succeeded" && succeeded === total) message = "Complete";
  else if (succeeded === total) message = "Waiting for job completion confirmation";
  else if (finish !== null) message = finish <= clock.now ? "Recalculating — processing is taking longer than estimated" :
    `${new Date(finish).toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit", second: "2-digit", timeZoneName: "short" })} (about ${formatImportTime(finish - clock.now)} remaining)`;
  if (unavailable) message = "Unavailable — waiting for updated job status";
  return <div style={{ color: "var(--text-on-inverse-secondary)", lineHeight: 1.7, marginBottom: "6px" }}>
    <strong style={{ color: "var(--text-on-inverse)", fontSize: "14px" }}>{jobCompletionPercent(succeeded, total, status).toFixed(1)}% complete</strong>
    <span> · {succeeded} / {total || "unknown"} segments successfully processed</span>
    <div>Estimated finish: {message}</div>
    {finish !== null && !unavailable && <div style={{ fontSize: "11px", color: "var(--text-on-inverse-muted)" }}>Estimate based on observed segment completion rate; updated every second.</div>}
  </div>;
}
