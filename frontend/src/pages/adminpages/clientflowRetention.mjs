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
      typeof row.credential_revoked !== "boolean" ||
      row.can_abandon !== (row.state === "reserved") ||
      !Array.isArray(row.retire_release_ids) || row.retire_release_ids.length !== 1 ||
      !RELEASE.test(row.retire_release_ids[0]) ||
      (["reserved", "execution_fenced"].includes(row.state) && row.closure !== null))
    throw new Error("Retentionstatus kunne ikke verificeres.");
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
