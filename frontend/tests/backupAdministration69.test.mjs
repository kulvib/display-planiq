import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { reserveBackupDownload } from "../src/pages/adminpages/backupDownload.mjs";

const page = readFileSync(new URL("../src/pages/adminpages/BackupAdministration.jsx", import.meta.url), "utf8");
const native = readFileSync(new URL("../src/pages/adminpages/backupDownload.mjs", import.meta.url), "utf8");
const nav = readFileSync(new URL("../src/pages/adminpages/AdminPage.jsx", import.meta.url), "utf8");
const grant = { ticket: "A".repeat(43), expires_in: 90 };

function fixture({ blocked = false } = {}) {
  const events = [];
  const popup = { closed: false, close() { this.closed = true; events.push("close"); } };
  const form = {
    append(input) { this.input = input; },
    submit() { events.push("submit"); },
    remove() { events.push("remove"); },
  };
  const input = {};
  const timers = [];
  const browser = {
    crypto: { randomUUID: () => "unique-target" },
    open(url, target) { events.push("open"); assert.equal(url, "about:blank"); assert.equal(target, "planiq-backup-unique-target"); return blocked ? null : popup; },
    setTimeout(callback) { timers.push(callback); },
  };
  const doc = {
    createElement(tag) { return tag === "form" ? form : input; },
    body: { append(element) { assert.equal(element, form); events.push("append"); } },
  };
  return { browser, doc, popup, form, input, timers, events };
}

test("confirmation reserves the browser target before awaiting password and submits once", () => {
  const f = fixture();
  const download = reserveBackupDownload(f.browser, f.doc);
  assert.deepEqual(f.events, ["open"]);
  download.submit(grant);
  assert.deepEqual(f.events, ["open", "append", "submit"]);
  assert.equal(f.form.method, "post");
  assert.equal(f.form.action, "/api/superadmin/backup/download");
  assert.equal(f.form.target, "planiq-backup-unique-target");
  assert.equal(f.input.type, "hidden");
  assert.equal(f.input.name, "ticket");
  assert.equal(f.input.value, grant.ticket);
  assert.throws(() => download.submit(grant));
  f.timers.forEach(fn => fn());
  assert.equal(f.input.value, "");
  assert.equal(f.events.at(-1), "remove");
  download.cancel();
  assert.equal(f.popup.closed, false);
});

test("popup blocked, cancelled, manually closed or invalid grant never submit", () => {
  const b = fixture({ blocked: true });
  assert.throws(() => reserveBackupDownload(b.browser, b.doc), /blokerer/);
  const f = fixture();
  const d = reserveBackupDownload(f.browser, f.doc);
  d.cancel();
  assert.throws(() => d.submit(grant));
  assert.deepEqual(f.events, ["open", "close"]);
  const c = fixture();
  const closed = reserveBackupDownload(c.browser, c.doc);
  c.popup.closed = true;
  assert.throws(() => closed.submit(grant));
  assert.deepEqual(c.events, ["open"]);
  const i = fixture();
  const invalid = reserveBackupDownload(i.browser, i.doc);
  assert.throws(() => invalid.submit({ ...grant, expires_in: 0 }));
  invalid.cancel();
  assert.deepEqual(i.events, ["open", "close"]);
});

test("backup confirmation uses native POST automatically, no second button or URL secret", () => {
  assert.match(page, /reserveBackupDownload\(\)[\s\S]*?await client\.post\(endpoint \+ "\/ticket"[\s\S]*?download\.submit\(data\)/);
  assert.match(page, /session\.throwIfAborted\(\);[\s\S]*?download\.submit\(data\)/);
  assert.match(page, /session\.addEventListener\("abort", cancel/);
  assert.match(page, /attempt\.current\?\.controller\.abort\(\)/);
  assert.match(page, /"expired"\]\.includes\(data.last_state\)/);
  assert.doesNotMatch(page, /Hent ZIP-fil|setGrant|buildApiUrl/);
  assert.doesNotMatch(page + native, /createObjectURL|\.blob\(|localStorage|sessionStorage/);
  assert.match(page, /Kontrollér din downloadmappe/);
  assert.match(nav, /key: "backup",[\s\S]*?superadminOnly: true,[\s\S]*?viewerAllowed: false/);
  assert.match(nav, /activeSection === "backup" && isSuperadmin/);
});


test("private qualification backup is distinct from the ordinary three packages", () => {
  assert.match(page, /tre ordinære ClientFlow-pakker/);
  assert.match(page, /privat kvalificeringspakke medtages separat/);
  assert.match(page, /Filen er ukrypteret og indeholder fortrolige data/);
});
