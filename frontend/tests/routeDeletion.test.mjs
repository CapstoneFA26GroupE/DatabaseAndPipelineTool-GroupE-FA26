import { test } from "node:test";
import assert from "node:assert/strict";
import { QueryClient, QueryObserver } from "@tanstack/react-query";
import { routeDeletionOptions, ROUTE_DELETE_KEY } from "../src/utils/routeDeletion.ts";

function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
function setup(remove) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { gcTime: Infinity } } });
  client.setQueryData(["routes"], [{ id: "a" }, { id: "b" }]);
  client.setQueryData(["segments"], [{ routeId: "a" }, { routeId: "b" }]);
  client.setQueryData(["jobRuns"], [{ routeId: "a" }, { routeId: "b" }]);
  const build = () => client.getMutationCache().build(client, routeDeletionOptions(client, remove));
  const pending = () => client.getMutationCache().findAll({ mutationKey: ROUTE_DELETE_KEY, status: "pending" }).map((m) => m.state.variables);
  const visible = () => client.getQueryData(["routes"]).filter((r) => !pending().includes(r.id)).map((r) => r.id);
  return { client, build, pending, visible };
}

test("slow deletion hides the route immediately and polling cannot resurrect it", async () => {
  const response = deferred(); const s = setup(() => response.promise);
  const finished = s.build().execute("a");
  assert.deepEqual(s.visible(), ["b"]);
  s.client.setQueryData(["routes"], [{ id: "a" }, { id: "b" }]);
  assert.deepEqual(s.visible(), ["b"]);
  response.resolve(); await finished;
  assert.deepEqual(s.visible(), ["b"]);
  assert.deepEqual(s.pending(), []);
  assert.deepEqual(s.client.getQueryData(["segments"]), [{ routeId: "b" }]);
  assert.deepEqual(s.client.getQueryData(["jobRuns"]), [{ routeId: "b" }]);
  s.client.clear();
});

test("a rejected deletion restores the route and preserves cached research metadata", async () => {
  const response = deferred(); const s = setup(() => response.promise);
  const mutation = s.build(); const finished = mutation.execute("a");
  const rejection = assert.rejects(finished, /active job/);
  assert.deepEqual(s.visible(), ["b"]);
  response.reject(new Error("Route has an active job")); await rejection;
  assert.deepEqual(s.visible(), ["a", "b"]);
  assert.equal(mutation.state.error.message, "Route has an active job");
  assert.equal(s.client.getQueryData(["segments"]).length, 2);
  assert.equal(s.client.getQueryData(["jobRuns"]).length, 2);
  s.client.clear();
});

test("concurrent deletion failure never restores another successfully deleted route", async () => {
  const a = deferred(), b = deferred(); const s = setup((id) => id === "a" ? a.promise : b.promise);
  const first = s.build().execute("a"); const second = s.build().execute("b");
  const rejected = assert.rejects(second, /denied/);
  assert.deepEqual(s.visible(), []);
  a.resolve(); await first;
  b.reject(new Error("denied")); await rejected;
  assert.deepEqual(s.visible(), ["b"]);
  s.client.clear();
});

test("deletion remains hidden until a slow list refresh has reconciled", async () => {
  const response = deferred(), refresh = deferred(); const s = setup(() => response.promise);
  const observer = new QueryObserver(s.client, { queryKey: ["routes"], queryFn: () => refresh.promise, staleTime: Infinity });
  const unsubscribe = observer.subscribe(() => {});
  const finished = s.build().execute("a");
  response.resolve();
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.deepEqual(s.pending(), ["a"]);
  assert.deepEqual(s.visible(), ["b"]);
  refresh.resolve([{ id: "b" }]); await finished;
  assert.deepEqual(s.visible(), ["b"]);
  assert.deepEqual(s.pending(), []);
  unsubscribe(); s.client.clear();
});

test("callbacks survive leaving the deleting component; only the selected route caches are removed", async () => {
  const response = deferred(); const s = setup(() => response.promise);
  s.client.setQueryData(["route", "a"], { id: "a" });
  s.client.setQueryData(["route", "b"], { id: "b" });
  s.client.setQueryData(["segments", "a"], [{ routeId: "a" }]);
  const finished = s.build().execute("a"); // No component/MutationObserver remains subscribed.
  response.resolve(); await finished;
  assert.equal(s.client.getQueryData(["route", "a"]), undefined);
  assert.equal(s.client.getQueryData(["segments", "a"]), undefined);
  assert.deepEqual(s.client.getQueryData(["route", "b"]), { id: "b" });
  s.client.clear();
});

test("uncertain timeout is reported and DELETE is never automatically retried", async () => {
  let calls = 0; const s = setup(async () => { calls++; throw new Error("Backend timeout"); });
  await assert.rejects(s.build().execute("a"), /timeout/);
  assert.equal(calls, 1);
  assert.deepEqual(s.visible(), ["a", "b"]);
  s.client.clear();
});
