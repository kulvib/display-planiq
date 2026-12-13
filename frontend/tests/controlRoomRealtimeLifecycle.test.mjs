import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import {
  createRealtimeRequestScope,
  realtimeRetryDelayMs,
  REALTIME_RETRY_MAX_MS,
  waitForRealtimeRetry,
  readRealtimeCapability,
  readRealtimeWake,
  bindVisibleRealtime,
  requestVisibleControlRoomRead,
} from "../src/utils/controlRoomRealtimeLifecycle.mjs";

const frontendRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (file) => fs.readFileSync(path.join(frontendRoot, file), "utf8");

test("retries back off, honor Retry-After, and never exceed the cap", () => {
  assert.equal(realtimeRetryDelayMs(1), 2000);
  assert.equal(realtimeRetryDelayMs(2), 4000);
  assert.equal(realtimeRetryDelayMs(3), 8000);
  assert.equal(realtimeRetryDelayMs(50), REALTIME_RETRY_MAX_MS);
  assert.equal(realtimeRetryDelayMs(1, { status: 429, retryAfterSeconds: 25 }), 25000);
  assert.equal(realtimeRetryDelayMs(5, { retryAfterSeconds: 3600 }), REALTIME_RETRY_MAX_MS);
});

test("a queued retry resolves immediately when the route or session is aborted", async () => {
  const authController = new AbortController();
  const scope = createRealtimeRequestScope(authController.signal);
  const sleeper = waitForRealtimeRetry(REALTIME_RETRY_MAX_MS, scope.signal);
  authController.abort();
  assert.equal(await sleeper, false);
  assert.equal(scope.signal.aborted, true);
  scope.cancel();
});

test("both pages preserve the 25s capability contract and bind all transport calls to one abortable session scope", () => {
  for (const page of ["src/pages/ClientInfoPage.jsx", "src/pages/clientdetailspage/ClientDetailsPage.jsx"]) {
    const source = read(page);
    assert.match(source, /bindVisibleRealtime\(\{ document, authSignal: getAuthSessionSignal\(\), run: runVisible \}\)/);
    assert.match(source, /while \(!signal\.aborted && getAuthToken\(\)\)/);
    assert.match(source, /waitForControlRoomRealtime\(capability, generation, 25\)/);
    assert.match(source, /requestControlRoomRealtimeWait\(capability, generation, timeoutSeconds, scope\.signal\)/);
    assert.match(source, /error\?\.status === 403/);
    assert.match(source, /readRealtimeCapability\(issued\)/);
    assert.match(source, /readRealtimeWake\(wake, generation\)/);
    assert.match(source, /if \(next\.reset\) \{ capability = null; continue; \}/);
    assert.doesNotMatch(source, /window\.setTimeout\(resolve, 2000\)/);
  }
});


test("strict realtime generation contract recognises zero and server reset", () => {
  assert.deepEqual(readRealtimeCapability({ capability: "scoped", generation: 0 }),
    { capability: "scoped", generation: 0 });
  assert.deepEqual(readRealtimeWake({generation: 0, changed: false}, 19),
    { generation: 0, changed: false, reset: true });
  assert.deepEqual(readRealtimeWake({generation: 4, changed: true}, 3),
    { generation: 4, changed: true, reset: false });
  assert.deepEqual(readRealtimeWake({generation: 4, changed: false}, 4),
    { generation: 4, changed: false, reset: false });
  for (const bad of [null, {}, {generation: "0", changed: false},
    {generation: -1, changed: false}, {generation: 1.5, changed: false},
    {generation: 1, changed: false}, {generation: 0, changed: true}]) {
    assert.throws(() => readRealtimeWake(bad, 0));
  }
  for (const bad of [null, {}, {capability:"",generation:0},
    {capability:"scoped",generation:"0"}, {capability:"scoped",generation:-1}]) {
    assert.throws(() => readRealtimeCapability(bad));
  }
});

test("hidden tab retires its exact subscription, visible tab gets a new scope, logout stops both", async () => {
  class Page extends EventTarget {
    visibilityState = "visible";
    change(value) {
      this.visibilityState = value;
      this.dispatchEvent(new Event("visibilitychange"));
    }
  }
  const page = new Page();
  const auth = new AbortController();
  const scopes = [];
  const stop = bindVisibleRealtime({document:page,authSignal:auth.signal,run:scope => {
    scopes.push(scope);
    return waitForRealtimeRetry(60000, scope.signal);
  }});
  page.change("visible");
  assert.equal(scopes.length, 1);
  page.change("hidden");
  assert.equal(scopes[0].signal.aborted, true);
  page.change("visible");
  assert.equal(scopes.length, 2);
  assert.notEqual(scopes[0], scopes[1]);
  assert.equal(scopes[1].signal.aborted, false);
  auth.abort();
  assert.equal(scopes[1].signal.aborted, true);
  page.change("hidden");
  page.change("visible");
  assert.equal(scopes.length, 2);
  stop();
  page.change("visible");
  assert.equal(scopes.length, 2);
});

test("initially hidden browser never acquires a capability", () => {
  const page = new EventTarget();
  page.visibilityState = "hidden";
  let calls = 0;
  const stop = bindVisibleRealtime({document:page,run:()=>{calls++;}});
  assert.equal(calls,0);
  stop();
  page.visibilityState = "visible";
  page.dispatchEvent(new Event("visibilitychange"));
  assert.equal(calls,0);
});


test("visible tab read reuses one existing poll and coalesces in-flight selections",()=>{
  let wakes=0;
  const wakeRef={current:()=>{wakes++;wakeRef.current=null;}};
  const resyncRef={current:false};
  assert.equal(requestVisibleControlRoomRead(false,wakeRef,resyncRef),false);
  assert.equal(wakes,0);
  assert.equal(resyncRef.current,false);
  assert.equal(requestVisibleControlRoomRead(true,wakeRef,resyncRef),true);
  assert.equal(wakes,1);
  assert.equal(resyncRef.current,false);
  for(let i=0;i<100;i++)requestVisibleControlRoomRead(true,wakeRef,resyncRef);
  assert.equal(wakes,1);
  assert.equal(resyncRef.current,true);
  // A later wake covers the queued invalidation with the same fresh read.
  wakeRef.current=()=>{wakes++;wakeRef.current=null;};
  requestVisibleControlRoomRead(true,wakeRef,resyncRef);
  assert.equal(wakes,2);
  assert.equal(resyncRef.current,false);
});
