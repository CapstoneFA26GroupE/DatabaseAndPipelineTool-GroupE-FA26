import { useMutation, useQueryClient } from "@tanstack/react-query";
import { retryRoute } from "../api/routes";

/**
 * S4 Ticket 6: one click to run a failed route through the pipeline again,
 * instead of "delete the route and import it again".
 */
export function RetryRouteButton({ routeId, onDark = false }: { routeId: string; onDark?: boolean }) {
  const queryClient = useQueryClient();
  const retry = useMutation({
    mutationFn: () => retryRoute(routeId),
    meta: { errorTitle: "Could not retry route" },
    onSuccess: () => queryClient.invalidateQueries(),
  });

  const color = onDark ? "var(--text-on-inverse)" : "var(--text-primary)";
  return (
    <button
      type="button"
      onClick={(e) => {
        e.stopPropagation();
        if (!confirm(`Retry route "${routeId}"? Its old segments and images are removed and it is downloaded again.`)) return;
        retry.mutate();
      }}
      disabled={retry.isPending}
      title="Download and upload this route again"
      style={{
        background: "none",
        border: `1px solid ${color}`,
        cursor: retry.isPending ? "not-allowed" : "pointer",
        padding: "2px 8px",
        opacity: retry.isPending ? 0.5 : 1,
        fontSize: "9px",
        fontWeight: 700,
        color,
        letterSpacing: "0.08em",
        textTransform: "uppercase",
        fontFamily: "var(--font-mono)",
      }}
    >
      {retry.isPending ? "Retrying…" : "↻ Retry"}
    </button>
  );
}
