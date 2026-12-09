// spots work that has sat in "queued" too long, which usually means the worker that runs it is not
// running (CS4273_S4_Ticket 10). the warning text uses the "<message> | How to fix: <hint>" format
// that FailureReason shows

// how long something may wait in the queue before the dashboard warns about it
export const STUCK_AFTER_MINUTES = 3;

export function minutesWaiting(sinceIso: string | null | undefined, now: number = Date.now()): number | null {
  if (!sinceIso) return null;
  const since = new Date(sinceIso).getTime();
  if (Number.isNaN(since)) return null;
  return Math.max(0, (now - since) / 60000);
}

// this returns a warning when queued work has waited too long, or null. waitingBehindOther is true when
// something else in the same queue is running right now, so the wait is expected and nothing is shown
export function stuckWarning(options: {
  queued: boolean;
  sinceIso: string | null | undefined;
  worker: string;
  what: string;
  waitingBehindOther?: boolean;
  now?: number;
}): string | null {
  const { queued, sinceIso, worker, what, waitingBehindOther = false, now = Date.now() } = options;
  if (!queued || waitingBehindOther) return null;
  const minutes = minutesWaiting(sinceIso, now);
  if (minutes === null || minutes < STUCK_AFTER_MINUTES) return null;
  const waited = minutes < 60 ? `${Math.floor(minutes)} min` : `${Math.floor(minutes / 60)} h`;
  return (
    `This ${what} has been queued for ${waited} and nothing has picked it up yet` +
    ` | How to fix: The ${worker} container is probably not running, or it is busy with another route.` +
    ` Run "docker compose ps" to check it, start it with "docker compose up -d ${worker}",` +
    ` and see "docker compose logs ${worker} --tail 50" for errors. Queued work starts on its own once the worker runs.`
  );
}
