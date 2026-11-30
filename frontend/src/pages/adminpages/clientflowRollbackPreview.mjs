const ID = /^clientflow-(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)-seq-([1-9]\d*)$/;
export const CHECK_LABELS = {
  approved_client:"Godkendt klient", operation_quiescence:"Ingen uafsluttede handlinger",
  active_update_identity:"Aktiv updateridentitet", registered_predecessor:"Registreret forgænger",
  fresh_source_status:"Aktuel klientstatus", immutable_source_trust:"Godkendt releasefil verificeret",
  source_accepts_signed_rollback:"Kilderelease understøtter signeret rollback",
  configured_signer:"Konfigureret signer", pinned_signer_and_policy:"Signer og sikkerhedspolitik matcher"
};
function snapshot(value) {
  const match=ID.exec(value?.target_release_id || "");
  return !!match && value.target_version===match.slice(1,4).join(".") &&
    Number.isSafeInteger(value.target_release_sequence) && value.target_release_sequence===Number(match[4]) &&
    /^[a-f0-9]{64}$/.test(value.bundle_sha256 || "");
}
export function validateRollbackPreview(value,clientId) {
  if (value?.mode!=="read_only_managed_rollback_review" || value.client_id!==clientId ||
      value.rollback_authorized!==false || value.local_predecessor_verified!==false ||
      value.execution_claim_verified!==false || typeof value.signing_enabled!=="boolean" ||
      !Array.isArray(value.checks) || value.checks.length===0 ||
      value.checks.some(c=>!Object.hasOwn(CHECK_LABELS,c.id)||typeof c.verified!=="boolean") ||
      new Set(value.checks.map(c=>c.id)).size!==value.checks.length ||
      ((value.source===null)!==(value.target===null)) ||
      (value.source!==null && (!snapshot(value.source)||!snapshot(value.target)||
        value.source.target_release_sequence<=value.target.target_release_sequence)))
    throw new Error("Rollbackreview kunne ikke verificeres.");
  return value;
}
