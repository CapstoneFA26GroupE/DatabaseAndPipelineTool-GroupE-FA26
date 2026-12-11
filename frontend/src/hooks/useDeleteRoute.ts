import { useMutation, useMutationState, useQueryClient } from "@tanstack/react-query";
import { deleteRoute } from "../api/routes";
import { ROUTE_DELETE_KEY, routeDeletionOptions } from "../utils/routeDeletion";

export function useDeleteRoute() {
  const client = useQueryClient();
  return useMutation(routeDeletionOptions(client, deleteRoute));
}

export function useDeletingRouteIds() {
  return useMutationState({
    filters: { mutationKey: ROUTE_DELETE_KEY, status: "pending" },
    select: (mutation) => mutation.state.variables as string,
  });
}
