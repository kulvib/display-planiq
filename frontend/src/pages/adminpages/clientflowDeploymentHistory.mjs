import { validatePendingRollbackInventory, validateRollbackQueue, ROLLBACK_QUEUE_LABELS } from "./clientflowRollbackPreview.mjs";
/** ClientFlow deployment states are authoritative backend observations, not % download. */
export const DEPLOYMENT_STEPS = Object.freeze([
  { state: "authorized", label: "Bestilt" },
  { state: "downloading", label: "Downloader" },
  { state: "verified", label: "Bundle verificeret" },
  { state: "staged", label: "Klargøring bekræftet" },
  { state: "activating", label: "Aktivering autoriseret" },
  { state: "health_check", label: "Helbredskontrol startet" },
]);
export const CANCELLABLE_STATES = new Set(["authorized", "downloading", "verified", "staged"]);
export const TERMINAL_STATES = new Set(["succeeded", "failed", "cancelled", "rolled_back", "recovery_failed"]);
export const ALL_STATES = new Set([...DEPLOYMENT_STEPS.map((s) => s.state), ...TERMINAL_STATES, "rolling_back"]);
const VERSION = /^\d+\.\d+\.\d+$/;
const RELEASE_ID = /^clientflow-\d+\.\d+\.\d+-seq-\d+$/;
const DEPLOYMENT_ID = /^[0-9a-f-]{36}$/i;

export function deploymentPresentation(state) {
  const name = String(state || "").toLowerCase();
  const index = DEPLOYMENT_STEPS.findIndex((step) => step.state === name);
  if (index >= 0) return { label: DEPLOYMENT_STEPS[index].label, color: "info", step: index, terminal: false };
  if (name === "succeeded") return { label: "Gennemført", color: "success", step: 6, terminal: true };
  if (name === "rolling_back") return { label: "Gendanner tidligere version", color: "warning", step: -1, terminal: false };
  if (name === "rolled_back") return { label: "Tidligere version gendannet", color: "warning", step: -1, terminal: true };
  if (name === "failed") return { label: "Opdatering fejlede", color: "error", step: -1, terminal: true };
  if (name === "recovery_failed") return { label: "Recovery fejlede", color: "error", step: -1, terminal: true };
  if (name === "cancelled") return { label: "Annulleret", color: "default", step: -1, terminal: true };
  return { label: "Ukendt status", color: "warning", step: -1, terminal: false };
}

// The canonical graph is enforced in clientflow_deployments.report_updater_event
// and authorize_activation. Every forward edge is mandatory. A later canonical
// state confirms preceding mandatory transitions, not individual subevents,
// physical activity, timestamps, downloaded bytes or percentage.
const STEP_TEXT = Object.freeze({
  passed: "Passeret", current: "Aktuelt trin", pending: "Afventer",
  unknown: "Ikke bekræftet", complete: "Bekræftet", blocked: "Blokeret",
});
const phase = (label, state) => ({label, state, status: STEP_TEXT[state]});

export function deploymentProgress(item) {
  const name = item?.state;
  const labels = ["Bestilling", "Download", "Bundle verificeret", "Klargøring",
    "Aktiveringstilladelse", "Helbredskontrol", "Afslutning"];
  const index = DEPLOYMENT_STEPS.findIndex(step => step.state === name);
  if (name === "succeeded") return labels.map((label, i) =>
    phase(label, i === 6 ? "complete" : "passed"));
  if (index < 0) return labels.map(label => phase(label, "unknown"));
  // authorized, verified, staged and activating are confirmed milestones,
  // not proof that local mutation is underway. Download and health_check
  // report start only. Later steps have no observation yet.
  const confirmed = new Set(["authorized", "verified", "staged", "activating"]);
  return labels.map((label, i) => phase(label,
    i < index ? "passed" :
    i === index ? (confirmed.has(name) ? "complete" : "current") : "unknown"));
}

const ROLLBACK_PHASES = Object.freeze([
  "Bestilling", "Klientbevis", "Backendautorisation",
  "Udførelsestilladelse", "Afslutningskvittering",
]);

export function rollbackProgress(state) {
  // The pending queue does not expose activation, download, cleanup or result
  // subevents. Never label those as observed, or treat a fence as success.
  const phases = {
    awaiting_client: ["complete", "current", "unknown", "unknown", "unknown"],
    awaiting_approval: ["complete", "complete", "current", "unknown", "unknown"],
    approved_waiting: ["complete", "complete", "complete", "current", "unknown"],
    approval_expired: ["complete", "complete", "blocked", "unknown", "unknown"],
    fenced: ["complete", "complete", "complete", "complete", "current"],
    cancellation_pending: ["complete", "unknown", "unknown", "unknown", "unknown"],
  };
  const states = Object.hasOwn(phases, state) ? phases[state] :
    ROLLBACK_PHASES.map(() => "unknown");
  return ROLLBACK_PHASES.map((label, i) => phase(label, states[i]));
}

export function rollbackSourcePresentation(source) {
  return source === "server" ? "Server" : source === "local" ? "Lokal klient" : "Ikke bekræftet";
}

export function rollbackStatusPresentation(state) {
  const details = {
    awaiting_client: "Backend har registreret bestillingen. Afventer klientens klargøringsbevis.",
    awaiting_approval: "Klientbeviset er modtaget. Afventer backendens autorisation.",
    approved_waiting: "Autorisation registreret. Udførelsestilladelse endnu ikke journalført. Den konkrete årsag til ventetiden fremgår ikke af køstatus.",
    approval_expired: "Autorisationens gyldighed er udløbet. Ingen afslutning er bekræftet.",
    fenced: "Udførelsestilladelse journalført. Udførelse og afslutningsresultat er endnu ikke bekræftet i køstatus.",
    cancellation_pending: "Afventer autentificeret annulleringskvittering. Rollback er ikke afsluttet.",
  };
  return {
    label: state === "approved_waiting" ? "Autoriseret · afventer udførelsestilladelse" :
      Object.hasOwn(ROLLBACK_QUEUE_LABELS, state) ? ROLLBACK_QUEUE_LABELS[state] : "Ukendt rollbackstatus",
    color: state === "approval_expired" ? "error" : "warning",
    detail: Object.hasOwn(details, state) ? details[state] : "Status kunne ikke verificeres.",
  };
}

export function validateDeploymentHistory(rows, { limit = 20, allowMissing = false } = {}) {
  if (rows == null && allowMissing) return [];
  if (!Array.isArray(rows) || rows.length > limit) throw new Error("Deploymenthistorik er ugyldig");
  const seen = new Set();
  for (const row of rows) {
    if (!row || !DEPLOYMENT_ID.test(row.id || "") || seen.has(row.id) ||
        !Number.isSafeInteger(row.client_id) || row.client_id < 1 ||
        !VERSION.test(row.target_version || "") ||
        !RELEASE_ID.test(row.target_release_id || "") ||
        !ALL_STATES.has(row.state) ||
        !row.requested_at || !row.state_updated_at ||
        (TERMINAL_STATES.has(row.state) ? !row.completed_at : Boolean(row.completed_at)) ||
        (row.client_name != null && (typeof row.client_name !== "string" || row.client_name.length > 255)) ||
        (row.failure_message != null && (typeof row.failure_message !== "string" || row.failure_message.length > 500)) ||
        (row.failure_code != null && (typeof row.failure_code !== "string" || row.failure_code.length > 100))) {
      throw new Error("Deploymenthistorik indeholder en ugyldig eller modstridende status");
    }
    seen.add(row.id);
  }
  return rows;
}


export function validateActiveDeployments(rows, complete) {
  if (typeof complete !== "boolean") throw new Error("Aktiv opdateringsstatus er ufuldstændig");
  validateDeploymentHistory(rows, { limit: 1000 });
  const clientIds = new Set();
  for (const row of rows) {
    if (TERMINAL_STATES.has(row.state) || clientIds.has(row.client_id)) {
      throw new Error("Aktiv opdateringsstatus er modstridende");
    }
    clientIds.add(row.client_id);
  }
  return rows;
}


/** Display-only projection of independent update and rollback journals. */
export function releaseOperationHistory(updates, rollbackRows, rollbackVerified) {
  const stamp = value => {
    if (typeof value !== "string" || !value) throw new Error("Ugyldig tidsangivelse");
    const result = Date.parse(/(?:Z|[+-]\d\d:?\d\d)$/i.test(value) ? value : value+"Z");
    if (!Number.isFinite(result)) throw new Error("Ugyldig tidsangivelse");
    return result;
  };
  const rows = updates.filter(row=>TERMINAL_STATES.has(row.state)).map(item=>({
    key:"update:"+item.id, type:"update", item, time:stamp(item.completed_at)
  }));
  let verified = false;
  try {
    if (rollbackVerified !== true || !Array.isArray(rollbackRows) || rollbackRows.length > 20)
      throw new Error("Rollbackhistorik ukendt");
    const seen = new Set();
    const added = rollbackRows.map(item => {
      const source = /^clientflow-(\d+\.\d+\.\d+)-seq-([1-9]\d*)$/.exec(item?.source_release_id || "");
      const target = /^clientflow-(\d+\.\d+\.\d+)-seq-([1-9]\d*)$/.exec(item?.target_release_id || "");
      if (!item || !DEPLOYMENT_ID.test(item.operation_id || "") || seen.has(item.operation_id) ||
          !Number.isSafeInteger(item.client_id) || item.client_id <= 0 ||
          typeof item.client_name !== "string" || item.client_name.length > 255 ||
          !source || !target || !Number.isSafeInteger(Number(source[2])) || !Number.isSafeInteger(Number(target[2])) ||
          Number(source[2]) <= Number(target[2]) || !["succeeded","failed","cancelled"].includes(item.state) ||
          ![null,"server","local"].includes(item.installation_source) ||
          item.observed_release_id !== (item.state === "succeeded" ? item.target_release_id : item.state === "failed" ? item.source_release_id : null))
        throw new Error("Rollbackhistorikkens binding afviger");
      seen.add(item.operation_id);
      return {key:"rollback:"+item.operation_id,type:"rollback",item,time:stamp(item.completed_at),sourceVersion:source[1],targetVersion:target[1]};
    });
    rows.push(...added);
    verified = true;
  } catch { /* Preserve verified update history, never infer empty rollback history. */ }
  rows.sort((a,b)=>b.time-a.time || a.key.localeCompare(b.key));
  return {rows:rows.slice(0,20),rollbackVerified:verified};
}


/** Read-only pending rollback status; never authorizes or cancels an order. */
export function activeRollbackHistory(status) {
  try {
    const reservations=validatePendingRollbackInventory(status?.pending_rollbacks,status?.pending_rollbacks_complete);
    const queue=validateRollbackQueue(status.rollback_queue,reservations);
    const entries=new Map(queue.entries.map(row=>[row.operation_id,row]));
    const clients=new Map((status.available_clients || []).map(row=>[row.id,row]));
    return {verified:true,rows:reservations.map(row=>{
      const actual=clients.get(row.client_id);
      const entry=entries.get(row.operation_id);
      const source=row.source_release_id.match(/^clientflow-(\d+\.\d+\.\d+)-seq-\d+$/);
      const target=row.target_release_id.match(/^clientflow-(\d+\.\d+\.\d+)-seq-\d+$/);
      if(!source || !target || !entry) throw new Error("Rollbackstatus afviger");
      return {id:row.operation_id,clientName:actual && actual.organization_id===row.organization_id ? actual.name : "Klient #"+row.client_id,
        sourceVersion:source[1],targetVersion:target[1],
        state:entry.state,label:ROLLBACK_QUEUE_LABELS[entry.state],
        installationSource:row.installation_source ?? null,
        observedAt:queue.observed_at,approvalExpiresAt:entry.approval_expires_at};
    })};
  } catch {return {verified:false,rows:[]};}
}
