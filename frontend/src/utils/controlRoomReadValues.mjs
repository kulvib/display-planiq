// Pure presentation shared by the ordinary Control Room and the scoped
// machine read. No session, API, credentials, timers or order authority.
import {ubuntuInventoryView, firmwareInventoryView, diagnosticServiceLevel, livestreamDiagnosticsView} from "./controlRoomPresentation.mjs";

export function formatDateTime(value, withSeconds = false) {
  if (!value) return "ukendt";
  const raw = String(value);
  const date = new Date(raw.endsWith("Z") || /[+-]\d{2}:?\d{2}$/.test(raw) ? raw : `${raw}Z`);
  if (Number.isNaN(date.getTime())) return "ukendt";

  return new Intl.DateTimeFormat("da-DK", {
    timeZone: "Europe/Copenhagen",
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: withSeconds ? "2-digit" : undefined,
    hour12: false,
  }).format(date);
}

export function formatUptime(value) {
  if (value === null || value === undefined || value === "") return "ukendt";
  const raw = String(value).trim();

  let totalSeconds = Number.parseInt(raw, 10);
  if (raw.includes(":")) {
    const parts = raw.split(":").map((part) => Number.parseInt(part, 10) || 0);
    if (parts.length === 3) totalSeconds = parts[0] * 3600 + parts[1] * 60 + parts[2];
    if (parts.length === 2) totalSeconds = parts[0] * 60 + parts[1];
  }
  if (raw.includes("-") && raw.includes(":")) {
    const [days, hms] = raw.split("-");
    const [h = "0", m = "0", s = "0"] = hms.split(":");
    totalSeconds = (Number.parseInt(days, 10) || 0) * 86400 +
      (Number.parseInt(h, 10) || 0) * 3600 +
      (Number.parseInt(m, 10) || 0) * 60 +
      (Number.parseInt(s, 10) || 0);
  }

  if (!Number.isFinite(totalSeconds) || totalSeconds < 0) return raw || "ukendt";

  const days = Math.floor(totalSeconds / 86400);
  const hours = Math.floor((totalSeconds % 86400) / 3600);
  const mins = Math.floor((totalSeconds % 3600) / 60);
  const secs = totalSeconds % 60;

  if (days > 0) return `${days} d. ${hours} t. ${mins} min.`;
  if (hours > 0) return `${hours} t. ${mins} min.`;
  return `${mins} min. ${secs} sek.`;
}

// Shared, read-only ordinary System rows; the local caller uses measured
// status telemetry, not a manufactured operator session.
export function operationalSystemRows({client,clientOnline,uptime,lastSeen}) {
  return [
    {proofKey:"system_connection",label:"Forbindelse",
      value:clientOnline===true?"Online":clientOnline===false?"Offline":"Ukendt",
      color:clientOnline===true?"#22c55e":clientOnline===false?"#f87171":"rgba(203, 213, 225, 0.68)"},
    {proofKey:"system_uptime",label:"Oppetid",value:formatUptime(uptime??client?.uptime)},
    {proofKey:"system_last_seen",label:"Sidst set",value:formatDateTime(lastSeen||client?.presence?.status?.reported_at,true)},
  ];
}

export const installedClientflowVersion = version => version ? String(version).replace(/^v/i,"") : "Ukendt";
export const installedUbuntuVersion = client => client?.ubuntu_version || "ukendt";
export const updateCountValue = count => count === null ? "Ukendt" : count;

// No target version, order controls or mutation callbacks in the private
// machine read: this is only the ordinary installed/inventory display.
export function localSystemUpdateValues(control) {
  return [
    {installedLabel:"Installeret version",installed:installedClientflowVersion(control.client_version),
      installedProofKey:"system_installed_version"},
    {installedLabel:"Installeret Ubuntu",installed:installedUbuntuVersion(control),
      installedProofKey:"system_ubuntu_version",targetLabel:"Tilgængelige pakker",
      target:updateCountValue(ubuntuInventoryView(control).count),targetProofKey:"system_ubuntu_count"},
    {targetLabel:"Tilgængelige opdateringer",target:updateCountValue(firmwareInventoryView(control).count),
      targetProofKey:"system_firmware_count"},
  ];
}

export function normalizeNetworkStatus(value) {
  return String(value || "").trim().toLowerCase();
}

export function networkStatusLevel(client) {
  const status = normalizeNetworkStatus(client?.network_status);
  if (client?.network_has_connection === false || ["no_network", "disconnected", "missing"].includes(status)) return "error";
  if (status === "ok" || client?.network_has_connection === true) return "ok";
  return "warn";
}

export const hasDiagnosticValue = (value) => value !== null && value !== undefined && String(value).trim() !== "";

export const formatDiagnosticValue = (value, fallback = "ukendt") => {
  if (!hasDiagnosticValue(value)) return fallback;
  if (typeof value === "boolean") return value ? "Ja" : "Nej";
  if (Array.isArray(value)) return value.length ? value.join(", ") : fallback;
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
};

export const formatDiagnosticBoolean = (value, fallback = "ukendt") => {
  if (value === null || value === undefined || value === "") return fallback;
  return value ? "Ja" : "Nej";
};

export const formatDiagnosticDate = (value) => hasDiagnosticValue(value) ? formatDateTime(value, true) : "ukendt";

export function networkConnectionLabel(client, clientOnline) {
  const level=networkStatusLevel(client);
  return clientOnline === true ? level === "ok" ? "Forbundet" :
    level === "error" ? "Ingen forbindelse" : "Ikke verificeret" :
    "Senest rapporteret · ikke aktuel";
}

export function clientVersionLabel(client) {
  return client?.client_version ? `v${String(client.client_version).replace(/^v/i, "")}` : "";
}

export function fullscreenDiagnosticRow(client) {
  return { label: "Fuldskærm", value: client?.browser_fullscreen === "fullscreen" ? "Ja" :
    client?.browser_fullscreen === "windowed" ? "Nej" : "Ukendt",
    level: client?.browser_fullscreen === "fullscreen" ? "ok" :
    client?.browser_fullscreen === "windowed" ? "warn" : "neutral" };
}

export const criticalServiceDefinitions=Object.freeze([
  ["service_clientflow_status", "Backend sync", "clientflow-status-agent.service"],
  ["service_calendar_status", "Kalender", "clientflow-calendar.service"],
  ["service_browser_guard_status", "Browser Guard", "clientflow-browser-guard.service"],
  ["service_remote_terminal_status", "Terminal", "clientflow-terminal-agent.service"],
  ["service_admin_terminal_status", "Administrator terminal", "clientflow-root-terminal-broker.socket"],
  ["service_remote_desktop_status", "Fjernskrivebord", "clientflow-remote-desktop-agent.service"],
].map(Object.freeze));

export function criticalServiceRows(client) {
  return criticalServiceDefinitions.map(([field,label,unit])=>({label,value:client?.[field],service:true,unit}));
}

// Exact allowed public fields, adapted to the same ordinary presentation.
// Intentionally no IP/MAC, kiosk URL, private identity or live media status.
export function restrictedControlRows(control) {
  const client={...control, ...control.diagnostics.services, uptime:control.diagnostics.uptime,
    diagnostics_updated_at:control.diagnostics.updated_at, client_time_utc:control.diagnostics.client_time_utc};
  const ubuntu=ubuntuInventoryView(client), firmware=firmwareInventoryView(client);
  const mark=(proofKey,row)=>({...row,proofKey});
  const rows=[
    mark("client_version",{label:"ClientFlow version",value:clientVersionLabel(client)}),
    mark("ubuntu_version",{label:"Ubuntu version",value:client.ubuntu_version}),
    mark("uptime",{label:"Oppetid",value:formatUptime(client.uptime)}),
    mark("status_reported_at",{label:"Seneste varige status",value:formatDiagnosticDate(client.presence.status.status_reported_at)}),
    mark("network",{label:"Aktiv forbindelse",value:networkConnectionLabel(client,client.presence.is_online),level:networkStatusLevel(client)}),
    mark("fullscreen",fullscreenDiagnosticRow(client)),
    mark("timezone",{label:"Tidszone",value:client.system_timezone}),
    mark("ntp_enabled",{label:"NTP aktiveret",value:formatDiagnosticBoolean(client.ntp_enabled),level:client.ntp_enabled===true?"ok":"error"}),
    mark("ntp_synchronized",{label:"NTP synkroniseret",value:formatDiagnosticBoolean(client.ntp_synchronized),level:client.ntp_synchronized===true?"ok":"error"}),
    mark("diagnostics_updated_at",{label:"Diagnostik opdateret",value:formatDiagnosticDate(client.diagnostics_updated_at)}),
    mark("client_time_utc",{label:"Klientens UTC-tid",value:formatDiagnosticDate(client.client_time_utc)}),
    mark("ubuntu_inventory",{label:"Ubuntu-pakker",value:ubuntu.label,level:ubuntu.level}),
    mark("firmware_inventory",{label:"Firmware",value:firmware.label,level:firmware.level}),
  ];
  for (const [field,label,unit] of criticalServiceDefinitions) {
    if (!Object.hasOwn(control.diagnostics.services,field)) continue;
    const value=client[field];
    rows.push(mark(field,{label,value,unit,service:true,level:diagnosticServiceLevel(value,{
      online:client.presence.is_online,expectedActive:unit!=="clientflow-remote-desktop-agent.service"})}));
  }
  return rows;
}


// The local package/lock match is not an upstream version or running binary proof.
export function chromePackageView(client) {
  const row=client?.chrome_package;
  const valid=value=>typeof value==="string"&&/^[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}-[1-9][0-9]{0,5}$/.test(value);
  const installed=valid(row?.installed_version)?row.installed_version:"Ukendt";
  const target=valid(row?.active_lock_version)?row.active_lock_version:"Ukendt";
  const result={installed,target,label:"Ikke verificeret",level:"warn"};
  if(row?.schema_version!==1)return result;
  if(row.state==="stale"||client?.presence?.status?.is_online!==true)
    return {...result,label:"Senest rapporteret · ikke aktuel"};
  if(installed==="Ukendt"||target==="Ukendt")return result;
  if(row.state==="matches_active_lock"&&installed===target)
    return {...result,label:"Matcher aktiv release",level:"ok"};
  if(row.state==="differs_from_active_lock"&&installed!==target)
    return {...result,label:"Afviger fra aktiv release",level:"error"};
  return result;
}


// Same diagnostic presentation as the ordinary panel. No viewer start or
// claim that publication alone proves browser playback.
export function localMediaDiagnosticRows(media) {
  const view=livestreamDiagnosticsView(media);
  return [
    {proofKey:"media_generation",label:"Generation",value:view.state,level:view.level},
    {proofKey:"media_producer",label:"Livestream-proces",value:view.process,level:view.processLevel},
    {proofKey:"media_upload",label:"Seneste medieupload",value:formatDiagnosticDate(media.last_upload_at)},
    {proofKey:"media_manifest",label:"Seneste manifest",value:formatDiagnosticDate(media.last_manifest_at)},
    {proofKey:"media_agent",label:"Seneste agentrapport",value:formatDiagnosticDate(media.agent_reported_at)},
  ];
}
