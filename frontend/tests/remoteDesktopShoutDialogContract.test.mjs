import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const source = readFileSync(new URL("../src/pages/clientdetailspage/remotedesktop/RemoteDesktop.jsx", import.meta.url), "utf8");

test("Shout out is a right-aligned toolbar action, not a desktop panel", () => {
  const files = source.indexOf("aria-pressed={activeTab === \"files\"}");
  const toolbar = source.slice(files, source.indexOf("</Paper>", files));
  assert.match(toolbar, /Shout out/);
  assert.match(toolbar, /ml: "auto"/);
  assert.match(toolbar, /disabled=\{!canControl \|\| shoutSending\}/);
  assert.doesNotMatch(source, /shoutPanel/);
  assert.match(source, /<Dialog\s+open=\{shoutOpen\}/);
  assert.match(source, /htmlInput: \{ maxLength: 120 \}/);
  assert.match(source, /type: "shout",\s+text: message,\s+duration: 8/);
});

test("Shout out closes on agent success, not on socket send, and retains draft on failure", () => {
  const result = source.slice(source.indexOf('if (msg.type === "shout_result")'), source.indexOf('if (msg.type === "file_activity")'));
  assert.match(result, /if \(!shoutAckTimerRef.current\) return;/);
  assert.match(result, /if \(msg.ok === false\) \{\s*setError\([^;]+;\s*\} else \{\s*setShoutText\(""\);\s*setShoutOpen\(false\);/);
  const send = source.slice(source.indexOf("const sendShout ="), source.indexOf("const getTransferFileKey ="));
  assert.doesNotMatch(send, /setShoutText\(""\)|setShoutOpen\(false\)|showActionMessage/);
  assert.match(send, /shoutSending \|\| shoutAckTimerRef.current/);
  assert.match(send, /6000/);
});

test("Shout out dialog preserves keyboard isolation and native viewer placement", () => {
  assert.match(source, /e.stopPropagation\(\);\s*if \(e.key === "Enter" && !e.nativeEvent.isComposing\)/);
  assert.match(source, /disableEscapeKeyDown=\{shoutSending\}/);
  assert.match(source, /\{remoteScreenPanel\}\s*<\/Stack>/);
  assert.match(source, /inert=\{activeTab !== "desktop" \? true : undefined\}/);
});

test("native toolbar centers confirmed physical resolution independently of canvas and zoom", () => {
  const viewer = readFileSync(new URL("../src/pages/clientdetailspage/remotedesktop/NativeRdpViewer.jsx", import.meta.url), "utf8");
  const toolbar = viewer.slice(viewer.indexOf('aria-label="Zoom"'), viewer.indexOf('title={fullscreen'));
  assert.match(toolbar, /confirmedDisplay\.width/);
  assert.match(toolbar, /confirmedDisplay\.height/);
  assert.match(toolbar, /justifySelf: "center", alignSelf: "center"/);
  assert.doesNotMatch(toolbar, /resolution\.sourceWidth|resolution\.displayWidth/);
  // Never project a previously selected client's geometry into this viewer.
  assert.match(source, /confirmedDisplay=\{confirmedDisplay\?\.clientId === Number\(clientId\) \? confirmedDisplay : null\}/);
  assert.match(source, /previous\?\.clientId === Number\(clientId\) && previous\.width === width && previous\.height === height/);
  assert.match(source, /\{ clientId: Number\(clientId\), width, height \}/);
  assert.match(source, /getChromeStatus\(clientId, \{ signal \}\)/);
  assert.match(source, /waitForControlRoomRealtime\(capability, generation, 25, signal\)/);
  assert.match(source, /scope\?\.cancel\(\)/);
  assert.match(source, /assertActiveAuthSession\(signal\)/);
  assert.match(source, /error\?\.name === "AbortError"/);
  assert.doesNotMatch(source, /getAuthToken/);
});

test("native toolbar pins zoom to the left and fullscreen/disconnect to the right of a true centered resolution", () => {
  const viewer = readFileSync(new URL("../src/pages/clientdetailspage/remotedesktop/NativeRdpViewer.jsx", import.meta.url), "utf8");
  const toolbar = viewer.slice(viewer.indexOf('{working && (\n          <Box sx={{ display: "grid"'), viewer.indexOf('{working && fullscreenError'));
  assert.match(toolbar, /gridTemplateColumns: \{ xs: "1fr auto", lg: "minmax\(0, 1fr\) auto minmax\(0, 1fr\)" \}/);
  assert.match(toolbar, /gridColumn: 1, gridRow: 1, justifySelf: "start"/);
  assert.match(toolbar, /gridColumn: \{ xs: "1 \/ -1", lg: "2" \}, gridRow: \{ xs: 2, lg: 1 \},\s*justifySelf: "center", alignSelf: "center"/);
  const right = toolbar.slice(toolbar.indexOf('justifyContent="flex-end"'));
  assert.match(right, /gridColumn: \{ xs: 2, lg: 3 \}, gridRow: 1,\s*justifySelf: "end", width: "max-content", maxWidth: "100%"/);
  assert.match(right, /onClick=\{toggleFullscreen\}/);
  assert.match(right, /onClick=\{disconnect\}>Afbryd/);
});


test("new server requires exact Shout out correlation while old server remains compatible", () => {
  assert.match(source, /shoutCorrelationRef\.current = msg\.shout_correlation === 1/);
  assert.match(source, /msg\.request_id !== shoutRequestIdRef\.current\) return/);
  assert.match(source, /crypto\.getRandomValues\(new Uint8Array\(16\)\)/);
  assert.match(source, /requestId \? 12000 : 6000/);
});
