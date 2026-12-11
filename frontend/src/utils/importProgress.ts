import type { Route, Segment, SegmentStatus } from "../api/types";

type Phase = "downloading" | "uploading";
interface Observation {
  status: SegmentStatus;
  since: number;
  measured: boolean;
  fraction: number;
}
export interface ImportSnapshot {
  version: 1;
  identity: string;
  startedAt: number | null;
  stoppedAt: number | null;
  routeStatus: Route["status"];
  updatedAt: number;
  segments: Record<string, Observation>;
  samples: Record<Phase, number[]>;
}

const statuses: SegmentStatus[] = ["download queue", "downloading", "upload queue", "uploading", "uploaded", "failed"];
const active = (status: SegmentStatus): status is Phase => status === "downloading" || status === "uploading";
const terminal = (status: SegmentStatus) => status === "uploaded" || status === "failed";
export const importIdentity = (route: Route) => `${route.id}:${route.createdAt}`;
export const importStorageKey = (route: Route) => `mila:import-progress:v1:${encodeURIComponent(importIdentity(route))}`;

/** Stored observations are timing hints only. Completion always comes from fresh API data. */
export function restoreImportSnapshot(raw: string | null, route: Route, now: number): ImportSnapshot | null {
  try {
    const value = JSON.parse(raw ?? "null") as ImportSnapshot | null;
    const time = (n: unknown) => typeof n === "number" && Number.isFinite(n) && n >= 0 && n <= now;
    if (!value || value.version !== 1 || value.identity !== importIdentity(route) ||
      !time(value.updatedAt) || !statuses.includes(value.routeStatus) ||
      !(value.startedAt === null || time(value.startedAt)) ||
      !(value.stoppedAt === null || time(value.stoppedAt)) ||
      !value.segments || typeof value.segments !== "object" || Array.isArray(value.segments) ||
      !value.samples || !["downloading", "uploading"].every((phase) => {
        const samples = value.samples[phase as Phase];
        return Array.isArray(samples) && samples.length <= 20 && samples.every((n) => Number.isFinite(n) && n > 0);
      }) || !Object.entries(value.segments).every(([id, s]) => /^\d+$/.test(id) && s &&
        statuses.includes(s.status) && time(s.since) && typeof s.measured === "boolean" &&
        Number.isFinite(s.fraction) && s.fraction >= 0 && s.fraction <= 1)) return null;
    return value;
  } catch {
    return null;
  }
}

export function observeImport(previous: ImportSnapshot | null, route: Route, segments: Segment[], now: number): ImportSnapshot {
  const existing = previous?.identity === importIdentity(route) ? previous : null;
  // A terminal route returning to the queue represents a retry, not an old import still running.
  const retry = existing && terminal(existing.routeStatus) && !terminal(route.status);
  const created = Date.parse(route.createdAt);
  const snapshot: ImportSnapshot = existing ? {
    ...existing, segments: { ...existing.segments },
    samples: { downloading: [...existing.samples.downloading], uploading: [...existing.samples.uploading] },
  } : {
    version: 1, identity: importIdentity(route), routeStatus: route.status,
    startedAt: terminal(route.status) ? null : Math.min(now, Number.isFinite(created) ? created : now),
    stoppedAt: null, updatedAt: now, segments: {}, samples: { downloading: [], uploading: [] },
  };
  if (retry) {
    snapshot.startedAt = now;
    snapshot.stoppedAt = null;
    snapshot.segments = {};
  }
  for (const segment of segments) {
    const old = snapshot.segments[segment.segmentId];
    if (!old || old.status !== segment.status) {
      // Only learn a phase we saw start and finish. Failure time and initial partial phases are excluded.
      if (old?.measured && active(old.status) && now > old.since &&
        ((old.status === "downloading" && ["upload queue", "uploading", "uploaded"].includes(segment.status)) ||
         (old.status === "uploading" && segment.status === "uploaded"))) {
        snapshot.samples[old.status] = [...snapshot.samples[old.status], now - old.since].slice(-20);
      }
      snapshot.segments[segment.segmentId] = {
        status: segment.status, since: now, measured: !!old && active(segment.status), fraction: 0,
      };
    }
  }
  snapshot.routeStatus = route.status;
  snapshot.updatedAt = now;
  const stopped = terminal(route.status) && segments.every((s) => terminal(s.status));
  snapshot.stoppedAt = stopped ? snapshot.stoppedAt ?? now : null;
  return snapshot;
}

export function estimateImport(snapshot: ImportSnapshot, route: Route, segments: Segment[], now: number) {
  const average = (phase: Phase, fallback: number) => {
    const values = snapshot.samples[phase];
    return values.length ? values.reduce((a, b) => a + b, 0) / values.length : fallback;
  };
  // Initial estimates until enough observed phase transitions are available (not video duration).
  const downloadMs = average("downloading", 60_000);
  const uploadMs = average("uploading", 30_000);
  const total = Math.max(segments.length, Object.keys(snapshot.segments).length);
  const uploaded = segments.filter((s) => s.status === "uploaded").length;
  const failed = segments.filter((s) => s.status === "failed");
  const complete = route.status === "uploaded" && total > 0 && uploaded === total;
  let work = 0;
  let remainingMs = 0;
  let overdue = false;
  const observations = { ...snapshot.segments };
  for (const segment of segments) {
    const observation = observations[segment.segmentId];
    const elapsed = Math.max(0, now - observation.since);
    let fraction = 0;
    if (segment.status === "uploaded") fraction = 1;
    if (segment.status === "upload queue") fraction = 0.65;
    if (active(segment.status)) {
      const duration = segment.status === "downloading" ? downloadMs : uploadMs;
      // Approach the phase boundary smoothly, but never invent the next status.
      const withinPhase = Math.min(0.95, 1 - Math.exp(-elapsed / duration));
      fraction = segment.status === "downloading" ? 0.65 * withinPhase : 0.65 + 0.35 * withinPhase;
      fraction = Math.max(observation.fraction, fraction);
      overdue ||= elapsed > duration;
      remainingMs += Math.max(duration * 0.05, duration - elapsed) + (segment.status === "downloading" ? uploadMs : 0);
    } else if (segment.status === "download queue") remainingMs += downloadMs + uploadMs;
    else if (segment.status === "upload queue") remainingMs += uploadMs;
    work += fraction;
    observations[segment.segmentId] = { ...observation, fraction };
  }
  const percent = complete ? 100 : Math.min(99, total ? work / total * 100 : 0);
  const activeSegments = segments.filter((s) => active(s.status));
  let stage = "Waiting for the download worker";
  if (route.status === "downloading" && !segments.length) stage = "Discovering route segments";
  if (segments.some((s) => s.status === "upload queue")) stage = "Waiting for the upload worker";
  if (activeSegments.length) stage = activeSegments.map((s) => `${s.status === "downloading" ? "Downloading / extracting" : "Uploading"} segment ${s.index}`).join("; ");
  if (total > 0 && uploaded === total) stage = "All known segments uploaded; awaiting route confirmation";
  if (failed.length) stage = `${failed.length} segment${failed.length === 1 ? "" : "s"} failed${activeSegments.length ? "; other segments are still processing" : "; retry required"}`;
  if (route.status === "failed") stage = "Import stopped; retry required";
  if (complete) stage = "Import complete";
  return {
    snapshot: { ...snapshot, segments: observations }, percent, complete, total, uploaded, failed, stage, overdue,
    elapsedMs: snapshot.startedAt === null ? null : Math.max(0, (snapshot.stoppedAt ?? now) - snapshot.startedAt),
    remainingMs: complete ? 0 : failed.length || route.status === "failed" || !total || uploaded === total ? null : remainingMs,
    learned: snapshot.samples.downloading.length > 0 && snapshot.samples.uploading.length > 0,
  };
}

export function formatImportTime(ms: number | null): string {
  if (ms === null) return "Not available";
  const seconds = Math.max(0, Math.floor(ms / 1000));
  const hours = Math.floor(seconds / 3600);
  return `${hours ? `${hours}h ` : ""}${Math.floor(seconds % 3600 / 60)}m ${seconds % 60}s`;
}
