import { API_BASE, apiFetch } from "./client";

// the depth quality check of a route (CS4273_S4_Ticket 10): queued from the route page, run by depth_eval_worker
export type DepthEvaluationStatus = "not_run" | "waiting_for_upload" | "pending" | "running" | "done" | "failed";

export interface DepthEvaluationRow {
  group: string | null;
  frames: number | null;
  scaleError: number | null; // +0.43 means distances are 43% too far
  flicker: number | null; // share the road depth changes between frames 50 ms apart
  frontVsWide: number | null; // median |log(wide / front)|
  usablePixels: number | null;
  problemFrames: number | null;
}

export interface DepthEvaluation {
  routeId: string;
  status: DepthEvaluationStatus;
  requestedAt: string | null;
  startedAt: string | null;
  finishedAt: string | null;
  error: string | null;
  frontFrames: number;
  wideFrames: number;
  problemFrames: number;
  keyFindings: string[];
  byPlace: DepthEvaluationRow[];
  cameraHeightM: number | null;
  reportAvailable: boolean;
}

interface RowResponse {
  group: string | null;
  frames: number | null;
  scale_error: number | null;
  flicker: number | null;
  front_vs_wide: number | null;
  usable_pixels: number | null;
  problem_frames: number | null;
}

interface DepthEvaluationResponse {
  route_id: string;
  status: DepthEvaluationStatus;
  requested_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  error: string | null;
  front_frames: number;
  wide_frames: number;
  problem_frames: number;
  key_findings: string[];
  by_place: RowResponse[];
  camera_height_m: number | null;
  report_available: boolean;
}

// this turns the api's snake_case response into the shape the ui uses
function mapRow(r: RowResponse): DepthEvaluationRow {
  return {
    group: r.group,
    frames: r.frames,
    scaleError: r.scale_error,
    flicker: r.flicker,
    frontVsWide: r.front_vs_wide,
    usablePixels: r.usable_pixels,
    problemFrames: r.problem_frames,
  };
}

export async function getDepthEvaluation(routeId: string): Promise<DepthEvaluation> {
  const r = await apiFetch<DepthEvaluationResponse>(`/depth-evaluation/summary?route_id=${encodeURIComponent(routeId)}`);
  return {
    routeId: r.route_id,
    status: r.status,
    requestedAt: r.requested_at,
    startedAt: r.started_at,
    finishedAt: r.finished_at,
    error: r.error,
    frontFrames: r.front_frames,
    wideFrames: r.wide_frames,
    problemFrames: r.problem_frames,
    keyFindings: r.key_findings ?? [],
    byPlace: (r.by_place ?? []).map(mapRow),
    cameraHeightM: r.camera_height_m,
    reportAvailable: r.report_available,
  };
}

export async function runDepthEvaluation(routeId: string): Promise<void> {
  await apiFetch(`/depth-evaluation/run?route_id=${encodeURIComponent(routeId)}`, { method: "POST" });
}

// the full html report opens in a new tab straight from the backend
export function depthEvaluationReportUrl(routeId: string): string {
  return `${API_BASE}/depth-evaluation/report?route_id=${encodeURIComponent(routeId)}`;
}
