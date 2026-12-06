/** The displayed catalog is never installation authority. */
import { validateActiveDeployments, validateDeploymentHistory } from "./clientflowDeploymentHistory.mjs";
export const BASELINE_ID = "clientflow-1.4.0-seq-1250";
export const BASELINE_VERSION = "1.4.0";
export const MAX_ORDER_CLIENTS = 25;
export const CLOSED_STANDARD_ID = "clientflow-1.4.1-seq-1251";
export const CLOSED_STANDARD_VERSION = "1.4.1";

function sourceVersions(policy) {
  const versions = policy.source_versions ?? [policy.source_version];
  if (!Array.isArray(versions) || !versions.length || versions.length > 499 ||
      new Set(versions).size !== versions.length || !versions.includes(policy.source_version) ||
      versions.some(v => !/^\d+\.\d+\.\d+$/.test(v || "") || v === policy.target_version))
    throw new Error("Ugyldige kompatible kildeversioner");
  return versions;
}

const UPDATE_BLOCKERS = new Set(["standard_binding_pending", "no_newer_release", "transition_closed", "control_not_verified"]);

export function updateBlockerMessage(policy, stableReleaseId) {
  switch (policy?.review_blocker) {
    case "standard_binding_pending": return "Opdatering er ikke frigivet i øjeblikket. Standardreleasens binding afventer afslutning.";
    case "no_newer_release": return "Ingen nyere release er frigivet til opdatering.";
    case "transition_closed": return "Opdatering er ikke frigivet i øjeblikket. Den registrerede releaseovergang er lukket for nye bestillinger.";
    case "control_not_verified": return "Opdatering er ikke frigivet i øjeblikket. Releasekontrollen kunne ikke verificeres.";
    default: return policy?.review_available === false && stableReleaseId === policy.target_release_id
      ? "Ingen nyere release er frigivet til opdatering." : "Opdatering er ikke frigivet i øjeblikket.";
  }
}

/** Validate a display-only registration projection against the existing policy. */
export function validateCompatibilityProjection(value, policy) {
  const versions = sourceVersions(policy);
  if (!value || value.deployment_authorized !== false ||
      value.target_release_id !== policy.target_release_id ||
      value.revision !== policy.revision || typeof value.requires_reboot !== "boolean" ||
      !Array.isArray(value.sources) || value.sources.length !== versions.length)
    throw new Error("Kompatibilitetsmatricen kunne ikke verificeres");
  const remaining = new Set(versions);
  const identities = new Set();
  for (const row of value.sources) {
    if (!row || !remaining.delete(row.version) ||
        typeof row.release_id !== "string" ||
        !row.release_id.startsWith("clientflow-" + row.version + "-seq-") ||
        !/^clientflow-\d+\.\d+\.\d+-seq-[1-9]\d*$/.test(row.release_id) ||
        identities.has(row.release_id) || typeof row.retained_in_registry !== "boolean")
      throw new Error("Ugyldig registreret kildeversion");
    identities.add(row.release_id);
  }
  return value;
}

export function validateStandardBaselineResponse(data) {
  const generic = data?.managed_catalog === true;
  const successor = !generic && data?.stable_release_id === CLOSED_STANDARD_ID;
  const expectedId = generic ? data.stable_release_id : successor ? CLOSED_STANDARD_ID : BASELINE_ID;
  const expectedVersion = generic ? data.stable_version : successor ? CLOSED_STANDARD_VERSION : BASELINE_VERSION;
  if (generic && (!/^\d+\.\d+\.\d+$/.test(expectedVersion || "") ||
      !new RegExp("^clientflow-" + expectedVersion.replaceAll(".", "\\.") + "-seq-[1-9]\\d*$").test(expectedId || "") ||
      data.cutover_enabled !== false || data.fleet_open !== false || data.standard_order_review_available !== false ||
      data.successor_pilot_review_available !== false || !Number.isSafeInteger(data.revision) || data.revision < 1 ||
      !data.managed_rollout)) throw new Error("Ugyldigt lukket managed katalog");
  if (!data || data.phase !== "standard_baseline" || data.stable_release_id !== expectedId ||
      data.stable_version !== expectedVersion || data.authorization_active !== false ||
      (successor && (data.cutover_enabled !== false || data.fleet_open !== false ||
        data.standard_order_review_available !== false || data.successor_pilot_review_available !== false ||
        typeof data.closed_standard_transition_pending !== "boolean" ||
        data.revision !== (data.closed_standard_transition_pending ? 2 : 3))) ||
      data.rollback_available !== false || data.fresh_install_open !== false ||
      typeof data.standard_order_review_available !== "boolean" ||
      data.client_inventory_complete !== true || !Array.isArray(data.available_clients) ||
      data.available_clients.length > 1000 || !Array.isArray(data.available_releases) ||
      data.available_releases.length !== 1 || data.available_releases[0]?.release_id !== expectedId ||
      data.available_releases[0]?.version !== expectedVersion ||
      data.available_releases[0]?.status !== "stable" ||
      data.available_releases[0]?.deployment_authorized !== false ||
      !Array.isArray(data.waves) || data.waves.length !== 0) {
    throw new Error("Standardrelease-oversigten kunne ikke verificeres");
  }
  const p = data.managed_rollout;
  if (p != null && (typeof p.review_available !== "boolean" ||
      !/^clientflow-\d+\.\d+\.\d+-seq-\d+$/.test(p.target_release_id || "") ||
      !/^\d+\.\d+\.\d+$/.test(p.target_version || "") ||
      ((!generic || p.review_available) && p.source_version !== data.stable_version) ||
      (p.review_available && (p.revision !== data.revision || data.closed_standard_transition_pending === true)) ||
      !Number.isSafeInteger(p.max_clients) || p.max_clients < 1 || p.max_clients > 1000 ||
      !Number.isSafeInteger(p.max_concurrent) || p.max_concurrent < 1 || p.max_concurrent > p.max_clients)) {
    throw new Error("Ugyldig managed releasepolitik");
  }
  if (p != null) {
    sourceVersions(p);
    if (p.review_blocker !== undefined &&
        (p.review_available ? p.review_blocker !== null : !UPDATE_BLOCKERS.has(p.review_blocker)))
      throw new Error("Ugyldig spærringsårsag for opdatering");
    // Previous backend snapshots remain readable during coordinated deployment.
    if (p.compatibility !== undefined) validateCompatibilityProjection(p.compatibility, p);
  }
  validateActiveDeployments(data.active_deployments, data.active_deployments_complete);
  validateDeploymentHistory(data.recent_deployments);
  const ids = new Set();
  for (const row of data.available_clients) {
    if (!row || !Number.isSafeInteger(row.id) || row.id <= 0 || ids.has(row.id) ||
        typeof row.name !== "string" || !row.name.trim() ||
        (row.organization_id != null && (!Number.isSafeInteger(row.organization_id) || row.organization_id <= 0)) ||
        (row.organization_name != null && typeof row.organization_name !== "string") ||
        (row.reported_version != null && !/^\d+\.\d+\.\d+$/.test(row.reported_version))) {
      throw new Error("Ugyldig klientoversigt");
    }
    ids.add(row.id);
  }
  return data;
}

export function eligibleOrderClients(status, managed = false) {
  if (managed) {
    const policy = status?.managed_rollout;
    if (policy?.review_available !== true || status?.client_inventory_complete !== true ||
        status?.active_deployments_complete !== true) return [];
    const active = new Set(status.active_deployments.map(row=>row.client_id));
    return status.available_clients.filter(row=>sourceVersions(policy).includes(row.reported_version) && !active.has(row.id));
  }
  if (status?.standard_order_review_available !== true || status?.client_inventory_complete !== true ||
      status?.active_deployments_complete !== true) return [];
  const active = new Set(status.active_deployments.map((row) => row.client_id));
  return status.available_clients.filter((row) => row.reported_version === "1.3.47" && !active.has(row.id));
}

export function validateManagedPreview(data, clientId, installedVersion) {
  if (data?.available === false && data.rollback_available === false) return null;
  if (data?.available !== true || data.client_id !== clientId ||
      data.source_version !== String(installedVersion || "").replace(/^v/i, "") ||
      !/^\d+\.\d+\.\d+$/.test(data.target_version || "") ||
      !/^clientflow-\d+\.\d+\.\d+-seq-\d+$/.test(data.target_release_id || "") ||
      !data.target_release_id.startsWith("clientflow-" + data.target_version + "-seq-") ||
      data.target_version === data.source_version ||
      !Number.isSafeInteger(data.revision) || data.revision < 1 ||
      !Number.isSafeInteger(data.max_clients) || data.max_clients < 1 || data.max_clients > 1000 ||
      !Number.isSafeInteger(data.max_concurrent) || data.max_concurrent < 1 || data.max_concurrent > data.max_clients ||
      (data.organization_id !== null && (!Number.isSafeInteger(data.organization_id) || data.organization_id < 1)) ||
      data.rollback_available !== false) throw new Error("Klientens releaseautorisation kunne ikke verificeres");
  return data;
}


export function validateOrderAvailability(data, policy = null) {
  if (policy) {
    if (data?.available !== true || data.target_release_id !== policy.target_release_id ||
        data.target_version !== policy.target_version || !sourceVersions(data).includes(policy.source_version) ||
        (policy.source_versions != null && JSON.stringify([...sourceVersions(data)].sort()) !== JSON.stringify([...sourceVersions(policy)].sort())) ||
        data.revision !== policy.revision || data.max_clients !== policy.max_clients ||
        data.max_concurrent !== policy.max_concurrent || data.rollback_available !== false ||
        !/^[a-f0-9]{64}$/.test(data.bundle_sha256 || "")) throw new Error("Releaseautorisation er ændret eller lukket");
    return data;
  }
  if (data?.available !== true || data.target_release_id !== BASELINE_ID ||
      data.target_version !== BASELINE_VERSION || !/^[a-f0-9]{64}$/.test(data.bundle_sha256 || "") ||
      !Number.isSafeInteger(data.revision) || data.revision < 1 ||
      data.max_clients !== MAX_ORDER_CLIENTS || data.rollback_available !== false) {
    throw new Error(data?.available === false ? "Udrulning afventer godkendelse af release og fysisk pilot" : "Releaseautorisation kunne ikke verificeres");
  }
  return data;
}

/** Selection hints only: neither matching telemetry nor a UI status grants authority. */
export function orderClientReadiness(status, managed = false) {
  const policy = managed ? status?.managed_rollout : null;
  const target = managed ? policy?.target_version : BASELINE_VERSION;
  const sources = managed ? (policy ? sourceVersions(policy) : []) : ["1.3.47"];
  const complete = status?.client_inventory_complete === true &&
    status?.active_deployments_complete === true;
  const eligible = new Set(eligibleOrderClients(status, managed).map(row => row.id));
  const active = new Set((status?.active_deployments ?? []).map(row => row.client_id));
  return (status?.available_clients ?? []).map(row => {
    let code;
    if (!complete) code = "inventory_unverified";
    else if (active.has(row.id)) code = "active_operation";
    else if (!row.reported_version) code = "unknown_source";
    else if (row.reported_version === target) code = "target_reported";
    else if (!sources.includes(row.reported_version)) code = "source_not_certified";
    else if (!eligible.has(row.id)) code = "authority_closed";
    else code = "reviewable";
    return { ...row, readiness: code };
  });
}

/** Check the exact reviewed destination again before submitting an order. */
export function requireUnchangedOrderDestination(authority, targetId, targetVersion, revision) {
  if (!authority || authority.target_release_id !== targetId ||
      authority.target_version !== targetVersion || authority.revision !== revision)
    throw new Error("Målversion eller releasekontrol er ændret – gennemgå bestillingen igen");
}

export function prepareOrderTargets(status, ids, managed = false) {
  const max = managed ? status.managed_rollout.max_clients : MAX_ORDER_CLIENTS;
  const available = new Map(eligibleOrderClients(status, managed).map((row) => [row.id, row]));
  if (!Array.isArray(ids) || !ids.length || ids.length > max ||
      new Set(ids).size !== ids.length || ids.some((id) => !available.has(id))) {
    throw new Error("Klientvalget er ændret eller ikke tilgængeligt – kontrollér oversigten igen");
  }
  return [...ids].sort((a,b) => a-b).map((id) => ({
    client_id: id, expected_source_version: available.get(id).reported_version,
  }));
}

export function verifyOrderResult(result, targets, releaseId = BASELINE_ID, requestId = null) {
  if (requestId !== null && result?.request_id !== requestId)
    throw new Error("Bestillingskvitteringen matcher ikke den gennemgåede bestilling");
  if (result?.target_release_id !== releaseId || !Array.isArray(result.deployments) ||
      result.deployments.length !== targets.length) throw new Error("Bestillingens resultat er ukendt – hent status før nyt forsøg");
  const expected = new Set(targets.map((row) => row.client_id));
  const deployments = new Set();
  for (const row of result.deployments) {
    if (!row || row.state !== "authorized" || !expected.delete(row.client_id) ||
        !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(row.deployment_id || "") || deployments.has(row.deployment_id)) {
      throw new Error("Bestillingens resultat er ukendt – hent status før nyt forsøg");
    }
    deployments.add(row.deployment_id);
  }
  return result;
}


// Browser recovery metadata is a locator, never an authorization or proof.
// Only IDs are stored; credentials, passwords and full order bodies are excluded.
export function receiptStorageKey(actorId) {
  if (!Number.isSafeInteger(actorId) || actorId <= 0) throw new Error("Bestillingskonto kunne ikke verificeres");
  return "clientflow.pending-order.v1." + actorId;
}

export function pendingOrderLocator(requestId, targetReleaseId, targets) {
  if (!/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(requestId || "") ||
      !/^clientflow-\d+\.\d+\.\d+-seq-[1-9]\d*$/.test(targetReleaseId || "") ||
      !Array.isArray(targets) || !targets.length || targets.length > 200 ||
      targets.some(row => !Number.isSafeInteger(row?.client_id) || row.client_id <= 0) ||
      new Set(targets.map(row=>row.client_id)).size !== targets.length)
    throw new Error("Bestillingsreferencen kunne ikke verificeres");
  return {request_id:requestId,target_release_id:targetReleaseId,
    targets:targets.map(row=>({client_id:row.client_id}))};
}

export function readPendingOrder(storage, actorId) {
  const raw = storage.getItem(receiptStorageKey(actorId));
  if (raw === null) return null;
  if (raw.length > 12000) throw new Error("Ugyldig lokal bestillingsreference");
  const parsed = JSON.parse(raw);
  return pendingOrderLocator(parsed.request_id, parsed.target_release_id, parsed.targets);
}

export function rememberPendingOrder(storage, actorId, locator) {
  const clean = pendingOrderLocator(locator.request_id, locator.target_release_id, locator.targets);
  if (readPendingOrder(storage, actorId)) throw new Error("En tidligere bestilling afventer afstemning");
  storage.setItem(receiptStorageKey(actorId), JSON.stringify(clean));
  if (JSON.stringify(readPendingOrder(storage, actorId)) !== JSON.stringify(clean))
    throw new Error("Bestillingsreferencen kunne ikke gemmes");
  return clean;
}

export function clearPendingOrder(storage, actorId, requestId) {
  if (readPendingOrder(storage, actorId)?.request_id !== requestId) return false;
  storage.removeItem(receiptStorageKey(actorId));
  return true;
}
