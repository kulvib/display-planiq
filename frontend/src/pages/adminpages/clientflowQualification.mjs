/** Server authority is necessary; a displayed qualification never grants an order. */
const SHA = /^[a-f0-9]{64}$/;
const VERSION = /^\d+\.\d+\.\d+$/;
const UUID = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/;

function validSnapshot(s) {
  return s && VERSION.test(s.target_version || "") &&
    Number.isSafeInteger(s.target_release_sequence) && s.target_release_sequence > 0 &&
    s.target_release_id === "clientflow-" + s.target_version + "-seq-" + s.target_release_sequence &&
    SHA.test(s.bundle_sha256 || "") && Number.isSafeInteger(s.bundle_size) && s.bundle_size > 0 &&
    SHA.test(s.release_candidate_sha256 || "") && /^[a-f0-9]{40}$/.test(s.source_commit || "") &&
    typeof s.release_approval_reference === "string" && s.release_approval_reference.length > 0;
}

export function eligibleQualificationClients(status) {
  if (status?.qualification_review_available !== true || status?.managed_rollout?.review_available !== false ||
      status?.closed_standard_transition_pending === true ||
      status?.client_inventory_complete !== true || status?.active_deployments_complete !== true ||
      !Array.isArray(status.active_deployments) || status.active_deployments.length ||
      !Array.isArray(status.available_clients)) return [];
  const scope = status.qualification_scope;
  if (scope != null) {
    if (scope.mode !== "incoming" || !Number.isSafeInteger(scope.client_id) || scope.client_id <= 0 ||
        scope.revision !== status.revision || scope.target_release_id !== status.managed_rollout.target_release_id ||
        scope.target_version !== status.managed_rollout.target_version ||
        scope.source_release_id !== status.stable_release_id ||
        scope.source_version !== status.stable_version ||
        !VERSION.test(scope.source_version || "") || scope.source_version === scope.target_version) return [];
    return status.available_clients.filter(row => row.id === scope.client_id && row.reported_version === scope.source_version);
  }
  return status.available_clients.filter(row => row.reported_version === status.managed_rollout.target_version);
}

export function validateQualificationPreview(data, status, client) {
  if (!client || !eligibleQualificationClients(status).some(row=>row.id === client.id) ||
      data?.available !== true || data.client_id !== client.id ||
      data.organization_id !== (client.organization_id ?? null) || data.revision !== status.revision ||
      data.window_seconds !== 1800 || data.ordinary_rollout_authorized !== false ||
      !validSnapshot(data.source) || !validSnapshot(data.target) ||
      data.source.target_release_id !== (status.qualification_scope?.source_release_id ?? status.managed_rollout.target_release_id) ||
      (status.qualification_scope != null &&
        (data.target.target_release_id !== status.qualification_scope.target_release_id ||
         data.target.target_version !== status.qualification_scope.target_version)) ||
      data.source.target_version !== client.reported_version ||
      data.target.target_release_sequence <= data.source.target_release_sequence ||
      data.target.target_version === data.source.target_version)
    throw new Error(data?.available === false ? "Kvalificering er lukket eller endnu ikke verificeret." : "Kvalificeringsgrundlaget er ændret.");
  return data;
}

export function verifyQualificationOrder(data, intent) {
  if (data?.client_id !== intent.client_id || !UUID.test(data.deployment_id || "") ||
      data.awaiting_client_arm !== true || data.ordinary_rollout_authorized !== false ||
      data.window_seconds !== intent.window_seconds ||
      !validSnapshot(data.source) || !validSnapshot(data.target) ||
      Object.keys(intent.source).some(k=>data.source[k] !== intent.source[k]) ||
      Object.keys(intent.target).some(k=>data.target[k] !== intent.target[k]))
    throw new Error("Bestillingens resultat er ukendt. Hent status før et nyt forsøg.");
  return data;
}
