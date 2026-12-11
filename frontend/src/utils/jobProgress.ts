export interface JobTiming {
  observedAt: number;
  initialSucceeded: number;
  succeeded: number;
  lastCompletion: number;
}

export function jobCompletionPercent(succeeded: number, total: number, status: string): number {
  if (!total) return 0;
  if (succeeded === total && status === "succeeded") return 100;
  return Math.min(99, Math.floor(1000 * succeeded / total) / 10);
}

export function observeJobTiming(previous: JobTiming, succeeded: number, now: number): JobTiming {
  // Resumed work can reset counts. Never count retained successes as newly processed.
  if (succeeded < previous.succeeded) return { observedAt: now, initialSucceeded: succeeded, succeeded, lastCompletion: now };
  return succeeded > previous.succeeded ? { ...previous, succeeded, lastCompletion: now } : previous;
}

export function estimateJobFinish(timing: JobTiming, total: number, failed: number, cancelled: number, status: string): number | null {
  const completed = timing.succeeded - timing.initialSucceeded;
  if (status !== "running" || failed || cancelled || completed <= 0 || total <= timing.succeeded) return null;
  const averageMs = (timing.lastCompletion - timing.observedAt) / completed;
  return averageMs > 0 ? timing.lastCompletion + averageMs * (total - timing.succeeded) : null;
}
