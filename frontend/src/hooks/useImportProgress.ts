import { useEffect, useState } from "react";
import type { Route, Segment } from "../api/types";
import { estimateImport, importStorageKey, observeImport, restoreImportSnapshot } from "../utils/importProgress";

export function useImportProgress(route: Route, segments: Segment[], unavailable = false) {
  const key = importStorageKey(route);
  const [state, setState] = useState(() => {
    const now = Date.now();
    let saved = null;
    try { saved = restoreImportSnapshot(localStorage.getItem(key), route, now); } catch { /* Private browsing. */ }
    return estimateImport(observeImport(saved, route, segments, now), route, segments, now);
  });

  useEffect(() => {
    function update() {
      if (unavailable) return; // Freeze the estimate when current backend status cannot be checked.
      const now = Date.now();
      setState((previous) => estimateImport(observeImport(previous.snapshot, route, segments, now), route, segments, now));
    }
    // Sync to new API observations immediately, independently of the one-second clock.
    update();
    const timer = window.setInterval(update, 1000);
    return () => window.clearInterval(timer);
  }, [route, segments, unavailable]);

  useEffect(() => {
    try { localStorage.setItem(key, JSON.stringify(state.snapshot)); } catch { /* Storage disabled/full: keep working in memory. */ }
  }, [key, state.snapshot]);
  // Fresh statuses override the previous clock tick immediately, including failures
  // and newly discovered segments. A cached 100% must never mask new incomplete work.
  return estimateImport(observeImport(state.snapshot, route, segments, state.snapshot.updatedAt), route, segments, state.snapshot.updatedAt);
}
