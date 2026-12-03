import { validatePendingRollbackInventory, validateRollbackQueue, ROLLBACK_QUEUE_LABELS } from "./clientflowRollbackPreview.mjs";
/** ClientFlow deployment states are authoritative backend observations, not % download. */
export const DEPLOYMENT_STEPS = Object.freeze([
  { state: "authorized", label: "Bestilt" },
  { state: "downloading", label: "Downloader" },
  { state: "verified", label: "Verificeret" },
  { state: "staged", label: "Klargjort" },
  { state: "activating", label: "Aktiverer" },
  { state: "health_check", label: "Kontrollerer" },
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
        sourceVersion:source[1],targetVersion:target[1],label:ROLLBACK_QUEUE_LABELS[entry.state]};
    })};
  } catch {return {verified:false,rows:[]};}
}
