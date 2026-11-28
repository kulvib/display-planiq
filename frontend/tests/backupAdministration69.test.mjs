import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const page = readFileSync(new URL("../src/pages/adminpages/BackupAdministration.jsx", import.meta.url), "utf8");
const nav = readFileSync(new URL("../src/pages/adminpages/AdminPage.jsx", import.meta.url), "utf8");
test("backup uses native POST download with one-time capability and no URL secret or blob", () => {
  assert.match(page, /client\.post\(endpoint \+ "\/ticket"/);
  assert.match(page, /method="post" target="_blank"/);
  assert.match(page, /action=\{endpoint \+ "\/download"\}/);
  assert.doesNotMatch(page, /buildApiUrl/);
  assert.match(page, /"expired"\]\.includes\(data.last_state\)/);
  assert.match(page, /type="hidden" name="ticket"/);
  assert.doesNotMatch(page, /createObjectURL|\.blob\(|localStorage|sessionStorage/);
  assert.match(page, /Kontrollér din downloadmappe/);
  assert.match(nav, /key: "backup",[\s\S]*?superadminOnly: true,[\s\S]*?viewerAllowed: false/);
  assert.match(nav, /activeSection === "backup" && isSuperadmin/);
});
