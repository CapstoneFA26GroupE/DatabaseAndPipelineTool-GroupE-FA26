import { test } from "node:test";
import assert from "node:assert/strict";
import { estimateImport, observeImport, restoreImportSnapshot, importStorageKey, formatImportTime } from "../src/utils/importProgress.ts";

const start = Date.parse("2026-12-09T12:00:00Z");
const route = (status = "downloading") => ({ id: "test|route", createdAt: new Date(start).toISOString(), status });
const segment = (id, status, error = null) => ({ segmentId: id, index: id, status, error });
const progress = (r, s, time = start, saved = null) => estimateImport(observeImport(saved, r, s, time), r, s, time);

test("empty or incomplete segment lists never complete", () => {
  for (const status of ["downloading", "uploaded", "failed"]) assert.equal(progress(route(status), []).complete, false);
  assert.equal(progress(route("uploaded"), []).percent, 0);
});
test("percentage advances every second within the confirmed phase", () => {
  const r = route(); const s = [segment(0, "downloading")];
  let p = progress(r, s);
  for (let second = 1; second <= 60; second++) {
    const next = progress(r, s, start + second * 1000, p.snapshot);
    assert.ok(next.percent > p.percent);
    assert.ok(next.percent < 65);
    p = next;
  }
});
test("queue time is not treated as processing", () => {
  const r = route("download queue"); const s = [segment(0, "download queue")];
  const p = progress(r, s);
  assert.equal(progress(r, s, start + 3600000, p.snapshot).percent, 0);
});
test("actual statuses override elapsed-time guesses", () => {
  const r = route(); const p = progress(r, [segment(0, "downloading")]);
  assert.equal(progress(r, [segment(0, "upload queue")], start + 1000, p.snapshot).percent, 65);
  const complete = progress(route("uploaded"), [segment(0, "uploaded")], start + 2000, p.snapshot);
  assert.equal(complete.percent, 100);
  assert.equal(complete.remainingMs, 0);
});
test("uploaded route with a failed segment cannot reach 100", () => {
  const p = progress(route("uploaded"), [segment(0, "uploaded"), segment(1, "failed", "Disk full")]);
  assert.equal(p.percent, 50);
  assert.equal(p.remainingMs, null);
  assert.equal(p.failed[0].error, "Disk full");
});
test("a large number of successes cannot round an unfinished import to 100", () => {
  const s = Array.from({ length: 1000 }, (_, id) => segment(id, id === 999 ? "uploading" : "uploaded"));
  let p = progress(route("uploaded"), s);
  p = progress(route("uploaded"), s, start + 1e9, p.snapshot);
  assert.equal(p.percent, 99);
  assert.equal(p.percent.toFixed(1), "99.0");
});
test("all segments require route confirmation and missing known segments block completion", () => {
  const p = progress(route(), [segment(0, "uploaded"), segment(1, "uploading")]);
  assert.equal(progress(route("uploaded"), [segment(0, "uploaded")], start + 1000, p.snapshot).complete, false);
  assert.equal(progress(route(), [segment(0, "uploaded")]).percent, 99);
});
test("learns successful observed phase durations, excluding initial partial phases and failures", () => {
  const r = route();
  let p = progress(r, [segment(0, "download queue")]);
  p = progress(r, [segment(0, "downloading")], start + 1000, p.snapshot);
  p = progress(r, [segment(0, "upload queue")], start + 21000, p.snapshot);
  p = progress(r, [segment(0, "uploading")], start + 22000, p.snapshot);
  p = progress(r, [segment(0, "uploaded")], start + 32000, p.snapshot);
  assert.deepEqual(p.snapshot.samples, { downloading: [20000], uploading: [10000] });
  assert.equal(p.learned, true);
  let failed = progress(r, [segment(0, "uploading")]);
  failed = progress(r, [segment(0, "failed")], start + 5000, failed.snapshot);
  assert.deepEqual(failed.snapshot.samples.uploading, []);
});
test("refresh restores timing, samples and progress without trusting cached success", () => {
  const r = route(); const s = [segment(0, "uploading")];
  const p = progress(r, s);
  const before = progress(r, s, start + 10000, p.snapshot);
  const restored = restoreImportSnapshot(JSON.stringify(before.snapshot), r, start + 10000);
  assert.deepEqual(progress(r, s, start + 10000, restored), before);
  const complete = progress(route("uploaded"), [segment(0, "uploaded")]);
  assert.ok(progress(route("uploaded"), [segment(0, "failed")], start + 1000, complete.snapshot).percent < 100);
});
test("retry resets attempt clock and preserves confirmed successful segments", () => {
  const p = progress(route("uploaded"), [segment(0, "uploaded"), segment(1, "failed")]);
  const retry = progress(route("download queue"), [segment(0, "uploaded"), segment(1, "download queue")], start + 60000, p.snapshot);
  assert.equal(retry.percent, 50);
  assert.equal(retry.elapsedMs, 0);
  assert.equal(retry.snapshot.stoppedAt, null);
});
test("elapsed timer freezes when terminal; unknown historical duration is not invented", () => {
  const p = progress(route(), [segment(0, "uploading")]);
  const done = progress(route("uploaded"), [segment(0, "uploaded")], start + 5000, p.snapshot);
  assert.equal(progress(route("uploaded"), [segment(0, "uploaded")], start + 20000, done.snapshot).elapsedMs, 5000);
  assert.equal(progress(route("uploaded"), [segment(0, "uploaded")]).elapsedMs, null);
});
test("corrupt, future, or unrelated storage is safely ignored", () => {
  const r = route(); const p = progress(r, [segment(0, "uploading")]);
  for (const raw of [null, "not json", "{}", JSON.stringify({ ...p.snapshot, updatedAt: start + 1 }), JSON.stringify({ ...p.snapshot, segments: { 0: null } })]) {
    assert.equal(restoreImportSnapshot(raw, r, start), null);
  }
  const recreated = { ...r, createdAt: new Date(start + 1000).toISOString() };
  assert.notEqual(importStorageKey(r), importStorageKey(recreated));
  assert.equal(restoreImportSnapshot(JSON.stringify(p.snapshot), recreated, start + 1000), null);
});
test("overdue estimates stay below completion and report recalculation", () => {
  const r = route("uploading"); const s = [segment(0, "uploading")];
  const p = progress(r, s);
  const late = progress(r, s, start + 10000000, p.snapshot);
  assert.ok(late.percent < 100);
  assert.equal(late.overdue, true);
});
test("duration formatting supports long imports", () => {
  assert.equal(formatImportTime(3661000), "1h 1m 1s");
  assert.equal(formatImportTime(null), "Not available");
});
