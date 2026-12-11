import type { QueryClient } from "@tanstack/react-query";
import type { Route, Segment, JobRun } from "../api/types";

export const ROUTE_DELETE_KEY = ["deleteRoute"] as const;

/** Keep the original cache while pending so failures can restore just that route.
 * The dashboard hides pending mutation IDs, even when polling returns old data.
 * Mutation-level callbacks continue running after a card unmounts or navigation.
 */
export function routeDeletionOptions(client: QueryClient, remove: (id: string) => Promise<void>) {
  return {
    mutationKey: ROUTE_DELETE_KEY,
    mutationFn: remove,
    retry: false,
    meta: { errorTitle: "Could not confirm route deletion — refreshing the route list" },
    onSuccess: (_result: void, routeId: string) => {
      client.setQueryData<Route[]>(["routes"], (routes) => routes?.filter((r) => r.id !== routeId));
      client.setQueryData<Segment[]>(["segments"], (segments) => segments?.filter((s) => s.routeId !== routeId));
      client.setQueryData<JobRun[]>(["jobRuns"], (jobs) => jobs?.filter((j) => j.routeId !== routeId));
      client.removeQueries({ queryKey: ["route", routeId] });
      client.removeQueries({ queryKey: ["segments", routeId] });
    },
    onSettled: async () => {
      // Stay pending (and hidden) until reconciliation finishes. Do not reissue DELETE
      // on a timeout: the backend may still be finishing its storage cleanup.
      await Promise.all([
        client.invalidateQueries({ queryKey: ["routes"] }),
        client.invalidateQueries({ queryKey: ["segments"] }),
        client.invalidateQueries({ queryKey: ["jobRuns"] }),
      ]);
    },
  };
}
