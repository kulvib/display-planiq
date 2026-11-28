import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const admin = readFileSync(path.join(root, "frontend/src/pages/adminpages/AdminPage.jsx"), "utf8");
const page = readFileSync(path.join(root, "frontend/src/pages/adminpages/OperationalIncidents.jsx"), "utf8");
const backend = readFileSync(path.join(root, "backend/service1/routers/operational_incidents.py"), "utf8");

test("incident view is gated by the superadmin-only admin section", () => {
  assert.match(admin, /key: "incidents"[\s\S]*?superadminOnly: true/);
  assert.match(admin, /activeSection === "incidents" &&[\s\S]*?isSuperadmin \?/);
  assert.match(backend, /Depends\(get_current_superadmin_user\)/);
});

test("incident view distinguishes active, stale and recovery states", () => {
  assert.match(page, /"active"/);
  assert.match(page, /"resolved"/);
  assert.match(page, /verification === "stale"/);
  assert.match(page, /En genstart løser aldrig automatisk en fejl/);
  assert.match(page, /genstarten var årsagen/);
  assert.match(page, /\.get\(`\/api\/superadmin\/operational-incidents/);
  assert.doesNotMatch(page, /localStorage|sessionStorage/);
});

test("fleet report coverage is gated, does not claim scanner execution, and distinguishes missing reports", () => {
  assert.match(backend, /@router\.get\("\/report-coverage"\)[\s\S]*?Depends\(get_current_superadmin_user\)/);
  assert.match(page, /Dækning af klientrapporter/);
  assert.match(page, /rapportdækningen kunne ikke hentes/i);
  assert.match(page, /fejldetektorens baggrundsscanner kører/);
  assert.match(page, /domain\.missing/);
  assert.match(page, /domain\.stale/);
  assert.match(page, /operational-incidents\/report-coverage/);
});


test("daily incident view prioritizes faults and never reports unverified history as empty", () => {
  assert.match(page, /operationProblems = operations\.filter\(\(row\) => row\.outcome !== "succeeded"\)/);
  assert.match(page, /visibleOperations = showAllOperations \? operations : operationProblems/);
  assert.match(page, /operationsVerified && !visibleOperations\.length/);
  assert.match(page, /setOperationsVerified\(false\)/);
  assert.match(page, /coverageIncomplete && <Alert/);
  assert.ok(page.indexOf('aria-label="Driftsfejlhistorik"') < page.indexOf("Dækning af klientrapporter"));
});

test("historical update results are collapsed and only fetched when requested", () => {
  assert.match(page, /\[historyOpen, setHistoryOpen\] = useState\(false\)/);
  assert.match(page, /if \(!historyOpen\) return/);
  assert.match(page, /historisk resultat er ikke i sig selv en aktiv driftsfejl/);
});

test("malformed incident timelines and retention results never become verified zero counts", () => {
  assert.match(page, /if \(!Array\.isArray\(data\?\.items\)\) throw new Error\("Ugyldigt svar fra hændelseshistorikken"\)/);
  assert.doesNotMatch(page, /data\.items \|\| \[\]/);
  const audit = readFileSync(path.join(root, "frontend/src/pages/adminpages/AuditLog.jsx"), "utf8");
  assert.match(audit, /Number\.isSafeInteger\(expiredCount\) && expiredCount >= 0/);
  assert.match(audit, /if \(!cleanupAllowed \|\| cleanupLoading\) return/);
  assert.match(audit, /if \(!Number\.isSafeInteger\(deletedCount\) \|\| deletedCount < 0\)/);
  assert.doesNotMatch(audit, /expired_count \|\| 0|deleted_count \|\| 0/);
});
