import {validateRollbackPreparation} from "./clientflowRollbackPreview.mjs";
const UUID=/^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/;
const ID=/^clientflow-(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)-seq-([1-9]\d*)$/;
const SHA=/^[a-f0-9]{64}$/;
export const selectedRollbackPath=clientId=>"/api/clientflow/release-administration/rollback/clients/"+clientId;
export function validateSelectedInventory(value,clientId,surveyId,version) {
  if(value?.client_id!==clientId||value.survey_id!==surveyId||!UUID.test(surveyId)||
      value.rollback_authorized!==false||!["queued","claimed","succeeded","failed","expired","cancelled"].includes(value.state)||
      !Array.isArray(value.versions)||value.versions.length>128)
    throw new Error("Releaseinventar kunne ikke verificeres");
  if(value.state!=="succeeded"){
    if(value.source!==null||value.versions.length)throw new Error("Ufærdigt releaseinventar");
    return value;
  }
  const src=value.source,match=ID.exec(src?.target_release_id||"");
  if(!match||src.target_version!==version||match.slice(1,4).join(".")!==version||
      src.target_release_sequence!==Number(match[4])||!SHA.test(src.bundle_sha256)||
      !Number.isSafeInteger(value.highest_release_sequence)||value.highest_release_sequence<src.target_release_sequence||
      !SHA.test(value.inventory_sha256)||!Number.isFinite(Date.parse(value.observed_at)))
    throw new Error("Klientens releaseidentitet afviger");
  const seen=new Set();
  for(const row of value.versions){
    const target=ID.exec(row?.release_id||"");
    const preferred=row?.server_status==="verified"?"server":
      row?.local_reported===true&&row.server_status==="not_retained"?"local":null;
    if(!target||seen.has(row.release_id)||row.version!==target.slice(1,4).join(".")||
        row.release_sequence!==Number(target[4])||row.release_sequence>=src.target_release_sequence||
        !["verified","unverified","absent","not_retained"].includes(row.server_status)||
        typeof row.local_reported!=="boolean"||row.local_payload_verified!==false||
        row.rollback_authorized!==false||row.preferred_source!==preferred||
        typeof row.order_available!=="boolean"||(row.order_available&&preferred===null))
      throw new Error("Rollbackversionens kilde afviger");
    validateRollbackBlockers(row);
    seen.add(row.release_id);
  }
  return value;
}
const ROLLBACK_BLOCKERS = new Set(["server_not_verified", "source_protocol_closed", "exact_pair_not_reviewed", "pair_not_verified"]);

export function validateRollbackBlockers(row) {
  // Older backends omit the advisory reason. It never grants permission.
  if (row.order_blockers === undefined) return;
  const blockers = row.order_blockers;
  if (!Array.isArray(blockers) || blockers.length > 2 ||
      new Set(blockers).size !== blockers.length || blockers.some(code => !ROLLBACK_BLOCKERS.has(code)) ||
      (row.order_available === true ? blockers.length !== 0 : blockers.length === 0))
    throw new Error("Ugyldig spærringsårsag for rollback");
}

export function rollbackBlockerMessage(row) {
  const blockers = row.order_blockers ?? [];
  const details = [];
  if (blockers.includes("server_not_verified"))
    details.push("Serverkopien kunne ikke verificeres. Lokal kopi bruges ikke automatisk i stedet.");
  if (blockers.includes("source_protocol_closed"))
    details.push(row.preferred_source === "server" ? "Server-rollback er ikke frigivet." : "Lokal rollback er ikke frigivet.");
  if (blockers.includes("exact_pair_not_reviewed"))
    details.push("Den præcise overgang mellem de to releases er endnu ikke godkendt.");
  if (blockers.includes("pair_not_verified"))
    details.push("Releaseovergangens integritet eller kompatibilitet kunne ikke verificeres.");
  return details.join(" ") || "Denne rollbackvej er endnu ikke frigivet til klienten.";
}

export function sourceLabel(row){
  if(row.server_status==="absent")return row.local_reported?"Lokal · Serverkopi mangler":"Serverkopi mangler";
  if(row.server_status==="unverified")return row.local_reported?"Lokal · Server ikke verificeret":"Server ikke verificeret";
  if(row.server_status==="verified")return row.local_reported?"Server + Lokal":"Server";
  return "Lokal";
}
export function selectedReceiptKey(actorId){
  if(!Number.isSafeInteger(actorId)||actorId<=0)throw new Error("Administrator ikke verificeret");
  return "clientflow.selected.rollback.v1."+actorId;
}
export function selectedLocator(value){
  if(!value||!UUID.test(value.request_id)||!UUID.test(value.survey_id)||
      !Number.isSafeInteger(value.client_id)||value.client_id<=0||
      !Number.isSafeInteger(value.expected_revision)||value.expected_revision<1||
      (value.expected_organization_id!==null&&(!Number.isSafeInteger(value.expected_organization_id)||value.expected_organization_id<=0))||
      !ID.test(value.source_id)||!ID.test(value.target_id)||
      Number(ID.exec(value.source_id)[4])<=Number(ID.exec(value.target_id)[4])||
      !["server","local"].includes(value.installation_source))
    throw new Error("Rollbackreference afviger");
  const {request_id,survey_id,client_id,expected_revision,expected_organization_id,source_id,target_id,installation_source}=value;
  return {request_id,survey_id,client_id,expected_revision,expected_organization_id,source_id,target_id,installation_source};
}
export function readSelectedLocator(storage,actorId){
  const raw=storage.getItem(selectedReceiptKey(actorId));
  if(raw===null)return null;
  if(raw.length>2048)throw new Error("Rollbackreference er for stor");
  return selectedLocator(JSON.parse(raw));
}
export function saveSelectedLocator(storage,actorId,value){
  if(readSelectedLocator(storage,actorId))throw new Error("Tidligere bestilling afventer afstemning");
  const locator=selectedLocator(value);
  storage.setItem(selectedReceiptKey(actorId),JSON.stringify(locator));
  if(JSON.stringify(readSelectedLocator(storage,actorId))!==JSON.stringify(locator))
    throw new Error("Rollbackreference kunne ikke gemmes");
  return locator;
}
export function clearSelectedLocator(storage,actorId,requestId){
  if(readSelectedLocator(storage,actorId)?.request_id!==requestId)return false;
  storage.removeItem(selectedReceiptKey(actorId));return true;
}
export function verifySelectedReceipt(value,locator,actorId){
  const status=validateRollbackPreparation(value,locator.client_id),doc=status.request;
  if(doc.schema_version!==2||doc.actor_user_id!==actorId||doc.operation_id!==locator.request_id||
      doc.survey_id!==locator.survey_id||doc.control_revision!==locator.expected_revision||
      doc.organization_id!==locator.expected_organization_id||
      doc.source.target_release_id!==locator.source_id||doc.target.target_release_id!==locator.target_id||
      doc.installation_source!==locator.installation_source)
    throw new Error("Rollbackkvittering afviger");
  return status;
}
