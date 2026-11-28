// Stable leaf keys remain the URL contract. Groups never confer permissions:
// the caller supplies the already-authorized leaf sections.
export const ADMIN_GROUPS = Object.freeze([
  Object.freeze({ key: "organization", label: "Organisation og brugere", keys: Object.freeze(["organisation", "access"]) }),
  Object.freeze({ key: "clients", label: "Klientadministration", keys: Object.freeze(["installation", "clientflow-releases"]) }),
  Object.freeze({ key: "operations", label: "Driftsovervågning", keys: Object.freeze(["incidents", "livestream"]) }),
  Object.freeze({ key: "system", label: "System og sikkerhed", keys: Object.freeze(["audit", "maintenance", "backup"]) }),
]);

export function groupAdminSections(visibleSections) {
  const byKey = new Map(visibleSections.map((section) => [section.key, section]));
  return ADMIN_GROUPS.map(({ key, label, keys }) => ({
    key, label, sections: keys.filter((id) => byKey.has(id)).map((id) => byKey.get(id)),
  })).filter((group) => group.sections.length > 0);
}

export function sectionForGroup(group, activeSection) {
  if (group.sections.some((section) => section.key === activeSection)) return activeSection;
  return group.sections[0]?.key ?? null;
}
