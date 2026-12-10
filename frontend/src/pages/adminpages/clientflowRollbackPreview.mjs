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



const UUID=/^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/;
const SHA=/^[a-f0-9]{64}$/;
export function validateRollbackPreparation(value,clientId) {
  const request=value?.request;
  if(value?.rollback_authorized!==false || !request || request.rollback_authorized!==false ||
      request.client_id!==clientId || !UUID.test(request.operation_id||"") || !SHA.test(value.request_sha256||"") ||
      !snapshot(request.source)||!snapshot(request.target)||request.source.target_release_sequence<=request.target.target_release_sequence ||
      !["requested","prepared","cancelled"].includes(value.state) ||
      (value.state==="prepared"&&!SHA.test(value.proof_sha256||"")) ||
      (value.state==="cancelled"&&(!value.cancellation||value.cancellation.operation_id!==request.operation_id||
        value.cancellation.request_sha256!==value.request_sha256)) ||
      (value.state!=="cancelled"&&value.cancellation!==null) ||
      (value.cancellation_ack!==undefined && (value.state!=="cancelled" ||
        value.cancellation_ack?.operation_id!==request.operation_id ||
        value.cancellation_ack?.request_sha256!==value.request_sha256 ||
        value.cancellation_ack?.local_claim_released!==true ||
        !SHA.test(value.cancellation_ack?.cancellation_sha256||""))) ||
      (value.execution!==undefined && !validExecution(value.execution,value.state)))
    throw new Error("Rollbackforberedelse kunne ikke verificeres.");
  return value;
}
export function canPrepareRollback(review,status) {
  return status?.preparation_enabled===true && status.operation===null && !!review?.source && !!review?.target &&
    review.rollback_authorized===false && review.checks.length===Object.keys(CHECK_LABELS).length &&
    review.checks.every(check=>check.verified===true);
}



function validExecution(execution,state) {
  if(state!=="prepared" || !execution)return false;
  if(execution.state==="closed")
    return execution.closure_authorized===true && Object.keys(execution).length===4 &&
      SHA.test(execution.result_sha256||"") && SHA.test(execution.closure_sha256||"");
  if(execution.closure_authorized!==false)return false;
  if(execution.state==="expired_unstarted_review")
    return Object.keys(execution).length===3 && SHA.test(execution.envelope_sha256||"");
  if(["result_recorded","cleanup_granted"].includes(execution.state))
    return Object.keys(execution).length===3 && SHA.test(execution.result_sha256||"");
  return ["approved","fenced"].includes(execution.state) && Object.keys(execution).length===5 &&
    SHA.test(execution.approval_sha256||"") && Number.isSafeInteger(execution.expires_at) &&
    typeof execution.delivery_enabled==="boolean";
}
export function canApproveRollback(status) {
  const operation=status?.operation;
  return status?.execution_enabled===true && status?.recovery?.requires_recovery!==true && operation?.state==="prepared" &&
    operation.request.schema_version!==2 &&
    operation.execution===undefined && SHA.test(operation.proof_sha256||"");
}
export function canCancelRollback(status) {
  const operation=status?.operation;
  return !!operation && status?.recovery?.requires_recovery!==true && operation.state!=="cancelled" &&
    !["fenced","expired_unstarted_review","result_recorded","cleanup_granted","closed"].includes(operation.execution?.state);
}
export function validateRollbackApproval(value,operation) {
  if(value?.rollback_authorized!==false || Object.keys(value).length!==3 ||
    value.operation_id!==operation.request.operation_id || !SHA.test(value.approval_sha256||""))
    throw new Error("Rollbackgodkendelse kunne ikke verificeres.");
  return value;
}



export function validateRollbackHistory(value) {
  if(value===null||value===undefined)return null;
  const installation=value.installation;
  if(!UUID.test(value.operation_id||"")||!SHA.test(value.closure_sha256||"")||
      !["succeeded","failed"].includes(value.outcome)||!snapshot(installation?.snapshot)||
      !Number.isSafeInteger(installation.highest_release_sequence)||
      installation.highest_release_sequence<installation.snapshot.target_release_sequence||
      (installation.previous_release_id!==null&&!ID.test(installation.previous_release_id||"")))
    throw new Error("Rollbackhistorik kunne ikke verificeres.");
  return value;
}



export function validateRollbackRecovery(value,operation) {
  if(value===undefined||value===null)return null;
  if(!operation||value.operation_id!==operation.request.operation_id||
      !["original_active","original_revoked","identity_mismatch"].includes(value.credential_state)||
      typeof value.requires_recovery!=="boolean"||
      (value.credential_state==="original_active"&&value.requires_recovery)||
      value.automatic_recovery_available!==false||value.local_claim_verified!==false)
    throw new Error("Rollbackidentitet kunne ikke verificeres.");
  return value;
}


export function validateRollbackRemoteRecovery(value,operation) {
  if(value===undefined||value===null)return null;
  const phases=["not_requested","queued","claimed","succeeded","failed","expired","cancelled"];
  const flags=["channel_available","can_prepare","can_authorize","can_resume","credential_install_reported"];
  if(!operation||value.operation_id!==operation.request.operation_id||value.request_sha256!==operation.request_sha256||
     value.rollback_authorized!==false||Object.keys(value).length!==10||
     !phases.includes(value.prepare_state)||!phases.includes(value.install_state)||
     flags.some(key=>typeof value[key]!=="boolean")||
     [value.can_prepare,value.can_authorize,value.can_resume].filter(Boolean).length>1||
     (!value.channel_available&&(value.can_prepare||value.can_authorize||value.can_resume))||
     (value.credential_install_reported&&(value.can_prepare||value.can_authorize||value.can_resume)))
    throw new Error("Rollback-recovery kunne ikke verificeres.");
  return value;
}

export function verifyRollbackRemoteCommand(value,operation) {
  if(value?.rollback_authorized!==false||Object.keys(value).length!==3||
     value.operation_id!==operation.request.operation_id||!UUID.test(value.command_id||""))
    throw new Error("Recoverykommando kunne ikke verificeres.");
  return value;
}


/** Verify the complete operator projection before enabling any rollback action. */
export function validateRollbackOperatorStatus(value, clientId, organizationId) {
  if(value?.rollback_authorized!==false || typeof value.preparation_enabled!=="boolean" ||
      typeof value.execution_enabled!=="boolean" || !Object.hasOwn(value,"operation"))
    throw new Error("Rollbackstatus kunne ikke verificeres.");
  const operation=value.operation===null ? null : validateRollbackPreparation(value.operation,clientId);
  if(operation && operation.request.organization_id!==organizationId)
    throw new Error("Rollbackorganisation er ændret.");
  if (value.approval_expired!==undefined || value.observed_at!==undefined) {
    const execution=operation?.execution;
    if (!Number.isSafeInteger(value.observed_at) || value.observed_at<=0 ||
        typeof value.approval_expired!=="boolean" ||
        value.approval_expired !== (execution?.state==="approved" && execution.expires_at<=value.observed_at))
      throw new Error("Rollbackgodkendelsens udløbsstatus kunne ikke verificeres.");
  }
  const recovery=validateRollbackRecovery(value.recovery,operation);
  if(operation && !recovery) throw new Error("Rollbackidentitet mangler.");
  return {...value,operation,recovery,
    remote_recovery:validateRollbackRemoteRecovery(value.remote_recovery,operation),
    last_completed:validateRollbackHistory(value.last_completed)};
}

/** Bind the reviewed snapshot to the actual selected organization and refresh generation. */
export function rollbackSnapshotCurrent(snapshot, {clientId, organizationId, version, refreshSignal, readRevision, available}) {
  return available===true && !!snapshot && snapshot.clientId===clientId &&
    snapshot.organizationId===organizationId && snapshot.version===version &&
    snapshot.refreshSignal===refreshSignal && snapshot.readRevision===readRevision;
}


/** Pending reservations are read-only locators, not verified execution status. */
export function validatePendingRollbackInventory(rows, complete) {
  if (complete !== true || !Array.isArray(rows) || rows.length > 1000)
    throw new Error("Rollbackoversigten er ufuldstændig");
  const clients=new Set(), operations=new Set();
  for (const row of rows) {
    const source=ID.exec(row?.source_release_id || "");
    const target=ID.exec(row?.target_release_id || "");
    if (!row || !Number.isSafeInteger(row.client_id) || row.client_id <= 0 ||
        clients.has(row.client_id) || !UUID.test(row.operation_id || "") ||
        operations.has(row.operation_id) || !source || !target ||
        !Number.isSafeInteger(Number(source[4])) || !Number.isSafeInteger(Number(target[4])) ||
        Number(source[4]) <= Number(target[4]) ||
        (Object.hasOwn(row,"installation_source") && ![null,"server","local"].includes(row.installation_source)) ||
        (row.organization_id !== null && (!Number.isSafeInteger(row.organization_id) || row.organization_id <= 0)))
      throw new Error("Rollbackreservationen kunne ikke verificeres");
    clients.add(row.client_id);
    operations.add(row.operation_id);
  }
  return rows;
}


export const MAX_ROLLBACK_BATCH = 4;

export function verifyRollbackBatchReceipt(value, requestId, revision, targets) {
  if (!UUID.test(requestId || "") || value?.request_id!==requestId ||
      value.revision!==revision || value.rollback_authorized!==false ||
      !Array.isArray(targets) || !targets.length || targets.length>MAX_ROLLBACK_BATCH ||
      !Array.isArray(value.preparations) || value.preparations.length!==targets.length)
    throw new Error("Samlet rollbackkvittering kunne ikke verificeres");
  const expected=new Map(targets.map(row=>[row.client_id,row]));
  const operations=new Set();
  for (const row of value.preparations) {
    const target=expected.get(row?.client_id);
    if (!target || row.organization_id!==target.expected_organization_id ||
        row.source_id!==target.source_id || row.target_id!==target.target_id ||
        !UUID.test(row.operation_id || "") || operations.has(row.operation_id) ||
        !SHA.test(row.request_sha256 || ""))
      throw new Error("Rollbackkvitteringens klientbinding afviger");
    expected.delete(row.client_id);
    operations.add(row.operation_id);
  }
  if (expected.size) throw new Error("Rollbackkvitteringen mangler klienter");
  return value;
}


// Stored browser data is only a locator for authenticated GET reconciliation.
export function rollbackBatchStorageKey(actorId) {
  if (!Number.isSafeInteger(actorId) || actorId <= 0) throw new Error("Rollbackkonto kunne ikke verificeres");
  return "clientflow.pending-rollback-batch.v1."+actorId;
}
export function rollbackBatchLocator(requestId, revision, targets, kind="preparation") {
  if (!["preparation","approval"].includes(kind)) throw new Error("Ukendt rollbackbestilling");
  const operations=new Set();
  if (!UUID.test(requestId || "") || !Number.isSafeInteger(revision) || revision <= 0 ||
      !Array.isArray(targets) || !targets.length || targets.length > MAX_ROLLBACK_BATCH)
    throw new Error("Ugyldig rollbackreference");
  const ids=new Set();
  const clean=targets.map(row=>{
    const source=ID.exec(row?.source_id || ""), target=ID.exec(row?.target_id || "");
    if (!row || !Number.isSafeInteger(row.client_id) || row.client_id <= 0 || ids.has(row.client_id) ||
        (row.expected_organization_id!==null && (!Number.isSafeInteger(row.expected_organization_id) || row.expected_organization_id<=0)) ||
        !source || !target || !Number.isSafeInteger(Number(source[4])) || !Number.isSafeInteger(Number(target[4])) ||
        Number(source[4])<=Number(target[4])) throw new Error("Ugyldig rollbackklientreference");
    ids.add(row.client_id);
    const base={client_id:row.client_id,expected_organization_id:row.expected_organization_id,
      source_id:row.source_id,target_id:row.target_id};
    if(kind==="preparation")return base;
    if(!UUID.test(row.operation_id||"") || operations.has(row.operation_id) ||
        !SHA.test(row.request_sha256||"") || !SHA.test(row.proof_sha256||""))
      throw new Error("Ugyldigt rollbackgodkendelsesbevis");
    operations.add(row.operation_id);
    return {...base,operation_id:row.operation_id,request_sha256:row.request_sha256,proof_sha256:row.proof_sha256};
  });
  // Preserve existing stored preparation locators across upgrades.
  return {request_id:requestId,revision,targets:clean,...(kind==="approval"?{kind}:{})};
}
export function readRollbackBatchLocator(storage, actorId) {
  const raw=storage.getItem(rollbackBatchStorageKey(actorId));
  if(raw===null)return null;
  if(raw.length>12000)throw new Error("Ugyldig rollbackreference");
  const value=JSON.parse(raw);
  return rollbackBatchLocator(value.request_id,value.revision,value.targets,value.kind);
}
export function rememberRollbackBatchLocator(storage,actorId,value) {
  const clean=rollbackBatchLocator(value.request_id,value.revision,value.targets,value.kind);
  if(readRollbackBatchLocator(storage,actorId))throw new Error("Tidligere rollbackbestilling afventer afstemning");
  storage.setItem(rollbackBatchStorageKey(actorId),JSON.stringify(clean));
  if(JSON.stringify(readRollbackBatchLocator(storage,actorId))!==JSON.stringify(clean))
    throw new Error("Rollbackreference kunne ikke gemmes");
  return clean;
}
export function clearRollbackBatchLocator(storage,actorId,requestId) {
  if(readRollbackBatchLocator(storage,actorId)?.request_id!==requestId)return false;
  storage.removeItem(rollbackBatchStorageKey(actorId));
  return true;
}


export function validateRollbackExecutionCapacity(value) {
  if(value?.complete!==true || value.rollback_authorized!==false ||
      !Number.isSafeInteger(value.limit) || value.limit<1 || value.limit>1000 ||
      !Number.isSafeInteger(value.occupied) || value.occupied<0 || value.occupied>1000)
    throw new Error("Rollbackkapacitet kunne ikke verificeres");
  return value;
}


export function rollbackApprovalTarget(status,reservation,client,revision) {
  const operation=status?.operation, request=operation?.request;
  if(!canApproveRollback(status) || status.recovery?.credential_state!=="original_active" ||
      !reservation || !client || request.client_id!==client.id || reservation.client_id!==client.id ||
      reservation.organization_id!==client.organization_id || request.organization_id!==client.organization_id ||
      request.operation_id!==reservation.operation_id || request.control_revision!==revision ||
      request.source.target_release_id!==reservation.source_release_id ||
      request.target.target_release_id!==reservation.target_release_id ||
      request.source.target_version!==client.reported_version)
    throw new Error("Rollbackgodkendelsen er ikke verificeret for den valgte klient");
  return {client_id:client.id,expected_organization_id:client.organization_id,
    source_id:request.source.target_release_id,target_id:request.target.target_release_id,
    operation_id:request.operation_id,request_sha256:operation.request_sha256,proof_sha256:operation.proof_sha256};
}
export function verifyRollbackApprovalBatchReceipt(value,requestId,revision,targets) {
  const locator=rollbackBatchLocator(requestId,revision,targets,"approval");
  if(value?.request_id!==requestId || value.revision!==revision || value.rollback_authorized!==false ||
      !Array.isArray(value.approvals) || value.approvals.length!==locator.targets.length)
    throw new Error("Samlet rollbackgodkendelseskvittering kunne ikke verificeres");
  const expected=new Map(locator.targets.map(row=>[row.client_id,row]));
  for(const row of value.approvals) {
    const target=expected.get(row?.client_id);
    if(!target || Object.keys(target).some(k=>row[k]!==target[k]) ||
        !SHA.test(row.approval_sha256||"") || !Number.isSafeInteger(row.expires_at) || row.expires_at<=0)
      throw new Error("Rollbackgodkendelseskvitteringens bevisbinding afviger");
    expected.delete(row.client_id);
  }
  if(expected.size)throw new Error("Rollbackgodkendelseskvitteringen mangler klienter");
  return value;
}
export function rollbackBatchPath(kind) {
  if(kind===undefined || kind==="preparation")return "/api/clientflow/release-administration/rollback/batches";
  if(kind==="approval")return "/api/clientflow/release-administration/rollback/approval-batches";
  throw new Error("Ukendt rollbackbestilling");
}
export function verifyRollbackOperationReceipt(value,locator) {
  const verify=locator.kind==="approval"?verifyRollbackApprovalBatchReceipt:verifyRollbackBatchReceipt;
  rollbackBatchPath(locator.kind);
  return verify(value,locator.request_id,locator.revision,locator.targets);
}


export const ROLLBACK_QUEUE_LABELS = {
  awaiting_client:"Afventer klientbevis",awaiting_approval:"Afventer godkendelse",
  approved_waiting:"Godkendt · afventer klient og kapacitet",approval_expired:"Godkendelse udløbet",
  fenced:"Tilladelse journalført · afventer afslutning",cancellation_pending:"Afventer annulleringskvittering"
};
export function validateRollbackQueue(value,reservations) {
  if(value?.complete!==true || value.rollback_authorized!==false ||
      typeof value.delivery_enabled!=="boolean" ||
      !Number.isSafeInteger(value.observed_at)||value.observed_at<=0||
      !Array.isArray(reservations)||!Array.isArray(value.entries)||value.entries.length!==reservations.length)
    throw new Error("Rollbackkø kunne ikke verificeres");
  const expected=new Map(reservations.map(r=>[r.operation_id,r.client_id]));
  for(const row of value.entries){
    if(!row||expected.get(row.operation_id)!==row.client_id||!expected.has(row.operation_id)||
        !Object.hasOwn(ROLLBACK_QUEUE_LABELS,row.state)||
        (row.approval_expires_at!==null&&(!Number.isSafeInteger(row.approval_expires_at)||row.approval_expires_at<=0))||
        (["awaiting_client","awaiting_approval"].includes(row.state)&&row.approval_expires_at!==null)||
        (row.state==="approved_waiting"&&!(row.approval_expires_at>value.observed_at))||
        (row.state==="approval_expired"&&(row.approval_expires_at===null||row.approval_expires_at>value.observed_at))||
        (row.state==="fenced"&&row.approval_expires_at===null))
      throw new Error("Rollbackkøens journalbinding afviger");
    expected.delete(row.operation_id);
  }
  if(expected.size)throw new Error("Rollbackkø mangler reservationer");
  return value;
}


/** Use only the server-observed expiry to request one fresh snapshot on the
 * existing realtime wait boundary. No new interval and no client authority. */
export function rollbackQueueRefreshDelay(status) {
  try {
    const reservations=validatePendingRollbackInventory(status?.pending_rollbacks,status?.pending_rollbacks_complete);
    const queue=validateRollbackQueue(status.rollback_queue,reservations);
    const pending=queue.entries.filter(row=>row.state==="approved_waiting");
    if(!pending.length)return Infinity;
    return Math.max(1000,(Math.min(...pending.map(row=>row.approval_expires_at))-queue.observed_at)*1000);
  } catch {return Infinity;}
}
