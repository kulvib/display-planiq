import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { ADMIN_GROUPS, groupAdminSections, sectionForGroup } from "../src/pages/adminpages/adminNavigation.mjs";

const source = readFileSync(new URL("../src/pages/adminpages/AdminPage.jsx", import.meta.url), "utf8");
const configured = [...source.matchAll(/key: "([^"]+)",\s*label: "([^"]+)"/g)]
  .map(([, key, label]) => ({ key, label }));

test("all existing administration sections have exactly one group, stable URL keys", () => {
  const grouped = ADMIN_GROUPS.flatMap((group) => group.keys);
  assert.equal(new Set(grouped).size, grouped.length);
  assert.deepEqual([...grouped].sort(), configured.map((s) => s.key).sort());
  assert.equal(groupAdminSections(configured).length, 4);
  assert.match(source, /next\.set\("section", key\)/);
  assert.match(source, /visibleSections\.some\(/);
});

test("organization admins and read-only users see no empty or unauthorized groups", () => {
  const admin = configured.filter((s) => ["organisation", "access"].includes(s.key));
  assert.deepEqual(groupAdminSections(admin).map((g) => g.key), ["organization"]);
  const viewer = configured.filter((s) => ["organisation", "installation", "audit"].includes(s.key));
  const groups = groupAdminSections(viewer);
  assert.deepEqual(groups.map((g) => g.key), ["organization", "clients", "system"]);
  assert.ok(groups.every((g) => g.sections.length === 1));
  assert.match(source, /section\.key !== "access" \|\| isAdmin \|\| isSuperadmin/);
  assert.match(source, /isViewer && section\.viewerAllowed !== false/);
  assert.deepEqual(groupAdminSections([]), []);
});

test("group switching opens first visible leaf and preserves an already selected leaf", () => {
  const groups = groupAdminSections(configured);
  const clients = groups.find((g) => g.key === "clients");
  assert.equal(sectionForGroup(clients, "audit"), "installation");
  assert.equal(sectionForGroup(clients, "clientflow-releases"), "clientflow-releases");
  assert.equal(sectionForGroup({sections: []}, "audit"), null);
  assert.match(source, /activeGroup\?\.sections\.length > 1/);
  assert.match(source, /aria-label="Administrationsområder"/);
});
