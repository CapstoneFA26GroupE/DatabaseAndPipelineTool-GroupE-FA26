import { useMutation, useQueryClient } from "@tanstack/react-query";
import { retryFailedSegments } from "../../api/routes";
import type { JobRun, Route, Segment } from "../../api/types";

export function RetryFailedRoutesButton({ routes, segments, jobRuns, unavailable }: {
  routes: Route[]; segments: Segment[]; jobRuns: JobRun[]; unavailable: boolean;
}) {
  const queryClient = useQueryClient();
  const failedIds = new Set(segments.filter(s => s.status === "failed").map(s => s.routeId));
  const failedRoutes = routes.filter(r => r.status === "failed" || failedIds.has(r.id));
  const eligible = failedRoutes.filter(r => ["uploaded", "failed"].includes(r.status) &&
    !segments.some(s => s.routeId === r.id && !["uploaded", "failed"].includes(s.status)) &&
    !jobRuns.some(j => j.routeId === r.id && ["queued", "running"].includes(j.status)));
  const retry = useMutation({
    retry: false,
    mutationFn: async (ids: string[]) => {
      const errors: string[] = [];
      let queued = 0;
      for (const id of ids) {
        try {
          const updated = await retryFailedSegments(id);
          queryClient.setQueryData(["route", id], updated);
          queryClient.setQueryData<Route[]>(["routes"], old => old?.map(r => r.id === id ? updated : r));
          queued++;
        } catch (error) {
          errors.push(`${id}: ${error instanceof Error ? error.message : "Could not queue retry"}`);
        }
      }
      return { queued, errors };
    },
    onSettled: async () => {
      // Reconcile even after a timeout: the request may have reached the server.
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["routes"] }),
        queryClient.invalidateQueries({ queryKey: ["route"] }),
        queryClient.invalidateQueries({ queryKey: ["segments"] }),
        queryClient.invalidateQueries({ queryKey: ["intersections"] }),
      ]);
    },
  });
  if (!failedRoutes.length && !retry.isPending && !retry.data) return null;
  return <div style={{ marginBottom: "var(--space-4)" }}>
    <button disabled={unavailable || retry.isPending || !eligible.length}
      onClick={() => retry.mutate(eligible.map(r => r.id))}
      style={{ padding: "10px 14px", border: "1px solid var(--border-subtle)", cursor: "pointer" }}>
      {retry.isPending ? "Queuing failed routes…" : `Retry failed routes (${eligible.length})`}
    </button>
    <p style={{ fontSize: "12px", marginTop: "6px" }}>Only failed import segments are retried; completed segments are preserved. Routes with active imports or jobs are skipped.</p>
    {retry.data && <p role="status">Retries queued for {retry.data.queued} route(s).</p>}
    {!!retry.data?.errors.length && <div role="alert"><p>Some retries could not be confirmed:</p><ul>{retry.data.errors.map(e => <li key={e}>{e}</li>)}</ul></div>}
  </div>;
}
