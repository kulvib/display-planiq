const UUID = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/;
const SHA = /^[a-f0-9]{64}$/;
const RELEASE = /^clientflow-\d+\.\d+\.\d+-seq-[1-9]\d*$/;

export function validateRetentionStatus(data, clientId, operationId = null) {
  if (data?.deletion_authorized !== false) throw new Error("Retentionstatus kunne ikke verificeres.");
  const row = data.operation;
  if (row === null && operationId === null) return null;
  if (!row || row.client_id !== clientId || !UUID.test(row.operation_id || "") ||
      (operationId !== null && row.operation_id !== operationId) ||
      !SHA.test(row.reservation_sha256 || "") ||
      !["reserved", "execution_fenced", "abandoned", "reconciled"].includes(row.state) ||
      typeof row.credential_revoked !== "boolean" || typeof row.can_recover_credential !== "boolean" ||
      (row.can_recover_credential && (!row.credential_revoked || row.state === "reserved")) ||
      row.can_abandon !== (row.state === "reserved") ||
      !Array.isArray(row.retire_release_ids) || row.retire_release_ids.length !== 1 ||
      !RELEASE.test(row.retire_release_ids[0]) ||
      (["reserved", "execution_fenced"].includes(row.state) && row.closure !== null))
    throw new Error("Retentionstatus kunne ikke verificeres.");
  if (row.remote_recovery !== undefined) {
    const remote = row.remote_recovery;
    const states = ["not_requested","queued","claimed","succeeded","failed","expired","cancelled"];
    if (!remote || remote.deletion_authorized !== false || !states.includes(remote.prepare_state) || !states.includes(remote.install_state) ||
        !["channel_available","can_prepare","can_authorize","can_resume","credential_install_reported"].every(k=>typeof remote[k]==="boolean") ||
        ((remote.can_prepare || remote.can_authorize) && (!remote.channel_available || !row.can_recover_credential)) ||
        ((remote.can_authorize || remote.can_resume) && remote.prepare_state!=="succeeded") ||
        (remote.can_resume && (!remote.channel_available || remote.can_authorize || remote.credential_install_reported))) throw new Error("Remote recoverystatus kunne ikke verificeres.");
  }
  return row;
}

export function verifyRetentionAbandonment(data, reviewed) {
  const receipt = data?.closure;
  if (data?.state !== "abandoned" || data.deletion_authorized !== false ||
      !receipt || receipt.operation_id !== reviewed.operation_id ||
      receipt.reservation_sha256 !== reviewed.reservation_sha256 ||
      !SHA.test(receipt.before_sha256 || "") || !Number.isSafeInteger(receipt.actor_user_id) ||
      receipt.actor_user_id <= 0)
    throw new Error("Annulleringskvitteringen kunne ikke verificeres.");
  return receipt;
}



export function verifyRetentionRecoveryCode(data, reviewed, keyId) {
  if (data?.deletion_authorized !== false || data.purpose !== "recovery" ||
      data.operation_id !== reviewed.operation_id || data.expected_key_id !== keyId ||
      !/^cfup_[A-Za-z0-9_-]{43}$/.test(data.code || "") ||
      typeof data.expires_at !== "string" || !Number.isFinite(Date.parse(data.expires_at)))
    throw new Error("Recoverykoden kunne ikke verificeres.");
  return {code:data.code, expires_at:data.expires_at};
}



export function verifyRetentionRemoteCommand(data, reviewed) {
  if (data?.deletion_authorized !== false || data.operation_id !== reviewed.operation_id ||
      !UUID.test(data.command_id || "") || Object.hasOwn(data,"code") || Object.hasOwn(data,"expected_key_id"))
    throw new Error("Remote recoverybestilling kunne ikke verificeres.");
  return data;
}
