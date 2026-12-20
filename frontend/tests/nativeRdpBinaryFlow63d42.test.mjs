import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import { test } from "node:test";

const source = fs.readFileSync(
  new URL("../public/native-rdp/transport-probe.js", import.meta.url), "utf8"
);

function harness() {
  const signals = [];
  let now = 0;
  let tick = () => {};
  let cleared = false;
  class FakeSocket {
    constructor(url, protocols) {
      this.url = url;
      this.protocols = protocols;
      this.bufferedAmount = 0;
      this.sent = [];
      this.listeners = new Map();
      this.closed = false;
    }
    addEventListener(type, fn) {
      this.listeners.set(type, [...(this.listeners.get(type) || []), fn]);
    }
    emit(type, data) {
      for (const fn of this.listeners.get(type) || []) fn({ data });
    }
    send(data) { this.sent.push(Uint8Array.from(data)); }
    close() { this.closed = true; }
  }
  const root = {
    WebSocket: FakeSocket,
    setInterval: fn => { tick = fn; return 1; },
    clearInterval: () => { cleared = true; },
  };
  const context = { window: root, ArrayBuffer, Uint8Array, Date };
  vm.runInNewContext(source, context, { filename: "transport-probe.js" });
  const failures = [];
  const protocol = ["binary", "planiq-ws-ticket", "A".repeat(43)];
  const install = () => root.PlanIQNativeRdpProbe.install({
    url: "wss://api.example.test/api/remote-desktop/browser/3/native-rdp/test/ws",
    now: () => now,
    onProgress: snapshot => signals.push(snapshot),
    onFailure: msg => failures.push(msg),
  });
  return {
    root, FakeSocket, failures, signals, protocol, install,
    tick: () => tick(), clock: v => { now = v; }, wasCleared: () => cleared,
  };
}

test("binary SOCKFS frames are split without copying, dropping or reordering any bytes", () => {
  const h = harness();
  const probe = h.install();
  const ws = new h.root.WebSocket(
    "wss://api.example.test/api/remote-desktop/browser/3/native-rdp/test/ws",
    h.protocol
  );
  ws.emit("open");
  const payload = Uint8Array.from({ length: 100001 }, (_, i) => i % 251);
  ws.send(payload.buffer);
  assert.ok(ws.sent.length > 1);
  assert.ok(ws.sent.every(frame => frame.length <= 16384));
  assert.deepEqual([...Buffer.concat(ws.sent.map(v => Buffer.from(v)))], [...payload]);
  assert.equal(probe.snapshot().toAgentBytes, payload.length);
  assert.equal(probe.snapshot().toAgentFrames, ws.sent.length);
  ws.emit("message", new Uint8Array([7, 8, 9]).buffer);
  assert.equal(probe.snapshot().fromAgentBytes, 3);
  assert.equal(probe.confirmVisible(), true);
  h.clock(60000);
  h.tick();
  assert.deepEqual(h.failures, []);
  assert.equal(JSON.stringify(probe.snapshot()).includes("api.example"), false);
  probe.dispose();
  assert.equal(h.root.WebSocket, h.FakeSocket);
});

test("invalid target or nonbinary websocket data fails closed", () => {
  const h = harness();
  h.install();
  assert.throws(() => new h.root.WebSocket("wss://attacker.invalid/", h.protocol), /Ikke-godkendt/);
  const ws = new h.root.WebSocket(
    "wss://api.example.test/api/remote-desktop/browser/3/native-rdp/test/ws",
    h.protocol
  );
  ws.emit("open");
  assert.throws(() => ws.send("RDP as text"), /binære/);
  assert.equal(ws.closed, true);
  assert.equal(h.failures.length, 1);
  assert.match(h.failures[0], /ikke-binær/);
});

test("stalled handshakes fail closed without requiring manual image confirmation", () => {
  for (const variant of ["no-send", "no-reply"]) {
    const h = harness();
    const probe = h.install();
    const ws = new h.root.WebSocket(
      "wss://api.example.test/api/remote-desktop/browser/3/native-rdp/test/ws",
      h.protocol
    );
    ws.emit("open");
    if (variant !== "no-send") ws.send(new Uint8Array([1, 2]));
    h.clock(variant === "no-send" ? 12000 : 20000);
    h.tick();
    assert.equal(h.failures.length, 1, variant);
    assert.equal(ws.closed, true, variant);
    assert.ok(h.wasCleared());
    assert.equal(probe.snapshot().visibleConfirmed, false);
    assert.equal(h.failures[0].includes("password"), false);
  }
});

test("bounded websocket buffer prevents silent unbounded queue growth", () => {
  const h = harness();
  h.install();
  const ws = new h.root.WebSocket(
    "wss://api.example.test/api/remote-desktop/browser/3/native-rdp/test/ws",
    h.protocol
  );
  ws.emit("open");
  ws.bufferedAmount = 2 * 1024 * 1024;
  assert.throws(() => ws.send(new Uint8Array([1])), /backpressure/);
  assert.equal(h.failures.length, 1);
  assert.equal(ws.sent.length, 0);
});

test("high-frequency RDP frames do not flood UI callbacks or lose any packet counts", () => {
  const h = harness();
  const probe = h.install();
  const ws = new h.root.WebSocket(
    "wss://api.example.test/api/remote-desktop/browser/3/native-rdp/test/ws",
    h.protocol
  );
  ws.emit("open");
  for (let i = 0; i < 2000; i++) {
    ws.send(Uint8Array.from([i % 251]));
    ws.emit("message", Uint8Array.from([i % 251]).buffer);
  }
  assert.ok(h.signals.length <= 2);
  assert.equal(probe.snapshot().toAgentFrames, 2000);
  assert.equal(probe.snapshot().fromAgentFrames, 2000);
  h.clock(1100);
  ws.send(Uint8Array.from([7]));
  assert.ok(h.signals.length <= 3);
  assert.equal(probe.snapshot().toAgentFrames, 2001);
  probe.dispose();
});

test("WSS queue and browser timer diagnostics contain only numbers", () => {
  const h = harness();
  const probe = h.install();
  const ws = new h.root.WebSocket(
    "wss://api.example.test/api/remote-desktop/browser/3/native-rdp/test/ws",
    h.protocol
  );
  ws.emit("open");
  ws.bufferedAmount = 128 * 1024;
  ws.send(new Uint8Array([1, 2, 3]));
  const stats = probe.snapshot();
  assert.equal(stats.peakOutboundQueueBytes, 128 * 1024);
  assert.equal(stats.lastOutboundQueueBytes, 128 * 1024);
  assert.equal(stats.toAgentBytes, 3);
  assert.equal(JSON.stringify(stats).includes("example.test"), false);
  h.clock(1800);
  h.tick();
  assert.equal(probe.snapshot().maxTimerSlipMs, 800);
  probe.dispose();
});


test("bidirectional RDP remains open beyond 45 seconds without manual confirmation", () => {
  const h = harness();
  const probe = h.install();
  const ws = new h.root.WebSocket(
    "wss://api.example.test/api/remote-desktop/browser/3/native-rdp/test/ws", h.protocol);
  ws.emit("open");
  ws.send(new Uint8Array([1]));
  ws.emit("message", new Uint8Array([2]).buffer);
  for (const at of [45000, 360000, 3600000]) {
    h.clock(at);
    h.tick();
    assert.equal(ws.closed, false);
    assert.deepEqual(h.failures, []);
  }
  assert.equal(probe.snapshot().visibleConfirmed, false);
  probe.dispose();
});

test("rapid bidirectional handshake progress is delivered even if the peer then goes quiet", () => {
  const h = harness();
  const probe = h.install();
  const ws = new h.root.WebSocket(
    "wss://api.example.test/api/remote-desktop/browser/3/native-rdp/test/ws", h.protocol);
  ws.emit("open");
  h.clock(10);
  ws.send(new Uint8Array([1, 2]));
  h.clock(20);
  ws.emit("message", new Uint8Array([3, 4]).buffer);
  assert.equal(h.signals.length, 1);
  assert.equal(probe.snapshot().toAgentBytes, 2);
  assert.equal(probe.snapshot().fromAgentBytes, 2);
  h.clock(1000);
  h.tick();
  assert.equal(h.signals.length, 2);
  assert.equal(h.signals[1].toAgentBytes, 2);
  assert.equal(h.signals[1].fromAgentBytes, 2);
  assert.equal(h.signals[1].visibleConfirmed, false);
  for (const at of [2000, 3000, 20000]) {
    h.clock(at);
    h.tick();
  }
  assert.equal(h.signals.length, 2);
  assert.deepEqual(h.failures, []);
  probe.dispose();
});

test("pending progress is discarded after disposal or protocol failure", () => {
  for (const variant of ["dispose", "failure"]) {
    const h = harness();
    const probe = h.install();
    const ws = new h.root.WebSocket(
      "wss://api.example.test/api/remote-desktop/browser/3/native-rdp/test/ws", h.protocol);
    ws.emit("open");
    h.clock(10);
    ws.send(new Uint8Array([1]));
    if (variant === "dispose") probe.dispose();
    else ws.emit("message", "not binary");
    h.clock(1000);
    h.tick();
    assert.equal(h.signals.length, 1, variant);
    assert.equal(h.failures.length, variant === "failure" ? 1 : 0);
    assert.ok(h.wasCleared());
    probe.dispose();
  }
});

test("the actual viewer publishes the first bidirectional transition before its telemetry throttle", () => {
  const viewer = fs.readFileSync(new URL("../public/native-rdp/viewer.js", import.meta.url), "utf8");
  let now = 100000;
  let tick = () => {};
  const messages = [];
  const listeners = new Map();
  class Socket {
    bufferedAmount = 0;
    listeners = new Map();
    addEventListener(type, cb) { this.listeners.set(type, cb); }
    emit(type, data) { this.listeners.get(type)?.({ data }); }
    send() {}
    close() {}
  }
  const canvas = { tagName: "CANVAS", addEventListener() {} };
  const status = { hidden: false, textContent: "" };
  const parent = { postMessage: value => messages.push(value) };
  const url = "wss://api.example.test/api/remote-desktop/browser/3/native-rdp/12345678-1234-1234-1234-123456789abc/ws";
  const window = {
    WebSocket: Socket, parent, location: { origin: "https://display.example.test" },
    crossOriginIsolated: true, addEventListener: (type, cb) => listeners.set(type, cb),
    setInterval: cb => { tick = cb; return 1; }, clearInterval: () => {},
    PlanIQNativeRdpViewport: { install: () => ({ dispose() {} }) },
  };
  const document = { getElementById: id => ({ canvas, status, viewport: {} })[id],
    querySelector: () => canvas, createElement: () => ({}), body: { appendChild() {} } };
  const context = vm.createContext({ window, document, URL, SharedArrayBuffer, ArrayBuffer, Uint8Array,
    Date: { now: () => now }, setTimeout: () => 1, clearTimeout() {} });
  vm.runInContext(source, context);
  vm.runInContext(viewer, context);
  listeners.get("message")({ source: parent, origin: window.location.origin, data: {
    type: "planiq-native-rdp-start", tunnelUrl: url, ticket: "A".repeat(43),
    subprotocol: "planiq-ws-ticket", username: "ci-only", password: "ci-only",
    fingerprint: Array(32).fill("aa").join(":"),
  } });
  const ws = new window.WebSocket(url, ["binary"]);
  ws.emit("open");
  assert.equal(status.hidden, false);
  now += 10;
  ws.send(new Uint8Array([1]));
  now += 10;
  ws.emit("message", new Uint8Array([2]).buffer);
  assert.equal(status.hidden, false);
  now = 101000;
  tick();
  assert.equal(status.textContent, "Forbundet");
  assert.equal(status.hidden, true);
  assert.equal(messages.filter(x => x.type === "planiq-native-rdp-status" && x.message === "Forbundet").length, 1);
  // Later telemetry is still throttled and idle traffic produces no user activity.
  now = 101100;
  ws.emit("message", new Uint8Array([3]).buffer);
  now = 102000;
  tick();
  assert.equal(messages.filter(x => x.type === "planiq-native-rdp-status" && x.message === "Forbundet").length, 1);
  assert.equal(messages.filter(x => x.type === "planiq-native-rdp-user-activity").length, 0);
});
