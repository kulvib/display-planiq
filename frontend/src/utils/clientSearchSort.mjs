// Pure client-side views over the already authorized Control Room projection.
// Never expand a user's access scope or request the backend on keystrokes.
export function organizationNamesById(organizations = []) {
  return new Map(organizations.map((org) => [String(org.id), String(org.name || "")]));
}

function normalized(value) {
  return String(value ?? "").normalize("NFKD").replace(/[\u0300-\u036f]/g, "").toLocaleLowerCase("da-DK").trim();
}

function organizationName(client, namesById) {
  return namesById.get(String(client?.organization_id ?? client?.organizationId ?? "")) || "";
}

export function clientMatchesSearch(client, search, namesById = new Map()) {
  const query = normalized(search);
  if (!query) return true;
  const fields = [
    client?.id,
    client?.name,
    client?.locality,
    client?.location,
    organizationName(client, namesById),
    client?.wifi_ip_address,
    client?.lan_ip_address,
  ];
  return fields.some((value) => normalized(value).includes(query));
}

export function clientPresenceState(client) {
  const online = client?.presence?.is_online;
  return online === true ? "online" : online === false ? "offline" : "unknown";
}

const COLLATOR = new Intl.Collator("da-DK", { numeric: true, sensitivity: "base" });

export function sortLivestreamClients(clients, order = "online", namesById = new Map()) {
  const sorted = [...clients];
  const byName = (a, b) => COLLATOR.compare(String(a.name || ""), String(b.name || "")) ||
    COLLATOR.compare(String(a.id ?? ""), String(b.id ?? ""));
  sorted.sort((a, b) => {
    if (order === "online") {
      const ranks = { online: 0, offline: 1, unknown: 2 };
      const rank = ranks[clientPresenceState(a)] - ranks[clientPresenceState(b)];
      if (rank !== 0) return rank;
    }
    if (order === "location") {
      const rank = COLLATOR.compare(String(a.locality || a.location || ""), String(b.locality || b.location || ""));
      if (rank !== 0) return rank;
    }
    if (order === "organization") {
      const rank = COLLATOR.compare(organizationName(a, namesById), organizationName(b, namesById));
      if (rank !== 0) return rank;
    }
    if (order === "manual") {
      const aOrder = Number.isFinite(Number(a.sort_order)) && a.sort_order != null ? Number(a.sort_order) : Infinity;
      const bOrder = Number.isFinite(Number(b.sort_order)) && b.sort_order != null ? Number(b.sort_order) : Infinity;
      if (aOrder !== bOrder) return aOrder - bOrder;
    }
    return order === "name_desc" ? -byName(a, b) : byName(a, b);
  });
  return sorted;
}

// Home is a presentation of the existing scoped bulk Control Room response,
// not a separate source of liveness. Naive server timestamps are UTC.
export const HOME_FLEET_REFRESH_MS = 60_000;
export const HOME_FLEET_MAX_AGE_MS = 70_000;

function utcMillis(value) {
  if (typeof value !== "string" || !value) return NaN;
  return Date.parse(/[zZ]$|[+-]\d{2}:?\d{2}$/.test(value) ? value : value + "Z");
}

function freshDomain(row, now) {
  const reported = utcMillis(row?.reported_at);
  const expires = utcMillis(row?.expires_at);
  return row?.is_online === true && row.reason === "fresh_online_status"
    && Number.isFinite(reported) && Number.isFinite(expires)
    && reported <= now && now < expires && reported < expires;
}

export function homeClientStatus(client, now = Date.now()) {
  const status = client?.presence?.status;
  const display = client?.presence?.display;
  const system = client?.presence?.system;
  const online = freshDomain(status, now) && client?.presence?.is_online === true;
  const report = utcMillis(status?.reported_at);
  const confirmedOffline = client?.presence?.is_online === false && status?.is_online === false
    && ["agent_not_online", "status_stale"].includes(status.reason)
    && Number.isFinite(report) && report <= now;
  const presence = online ? {tone:"success",label:"Online"}
    : confirmedOffline ? {tone:"error",label:"Offline"} : {tone:"neutral",label:"Status ukendt / udløbet"};
  const sameBoot = row => online && typeof status?.boot_id === "string" && status.boot_id.length > 0
    && row?.boot_id === status.boot_id && freshDomain(row, now);
  const systemBusy = client?.pending_reboot === true || client?.pending_shutdown === true
    || client?.pending_os_update === true || ["wakeup","rebooting","updating"].includes(client?.state);
  const kioskBusy = typeof client?.pending_chrome_action === "string"
    && client.pending_chrome_action !== "" && client.pending_chrome_action !== "none";
  const kiosk = !sameBoot(display) ? {tone:"neutral",label:"Kiosk ukendt"}
    : kioskBusy ? {tone:"warning",label:"Kiosk ændres"}
    : client.chrome_running === false && client.browser_requested === false ? {tone:"neutral",label:"Kiosk stoppet"}
    : client.chrome_running === false && client.browser_requested === true ? {tone:"error",label:"Kiosk ikke startet"}
    : client.chrome_running === true && client.browser_fullscreen === "fullscreen" ? {tone:"success",label:"Kiosk i fuldskærm"}
    : client.chrome_running === true && client.browser_fullscreen === "windowed" ? {tone:"warning",label:"Kiosk i vindue"}
    : {tone:"neutral",label:"Kiosktilstand ukendt"};
  const systemAgent = !sameBoot(system) ? {tone:"neutral",label:"Systemagent ukendt"}
    : systemBusy ? {tone:"warning",label:"Systemhandling i gang"} : {tone:"success",label:"Systemagent online"};
  const issues = Array.isArray(client?.health_issues) ? client.health_issues : [];
  const health = issues.some(issue => issue?.severity === "error" || issue?.severity === "critical")
    ? {tone:"error",label:"Rapporteret fejl"}
    : issues.length ? {tone:"warning",label:"Rapporteret opmærksomhedspunkt"} : null;
  return {presence,kiosk,system:systemAgent,health,
    version: typeof status?.agent_version === "string" && status.agent_version ? status.agent_version : null,
    reportedAt: Number.isFinite(report) && report <= now ? report : null};
}
