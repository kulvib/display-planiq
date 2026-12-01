/** Rotation inventory is an observation, not a release permission. */
const UUID=/^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/;
const SHA=/^[a-f0-9]{64}$/;
export const INVENTORY_LABELS=Object.freeze({
  queued:"Bestilt", claimed:"Indsamler", succeeded:"Rapport modtaget",
  failed:"Fejl", expired:"Udløbet", cancelled:"Annulleret",
});
export function validateRotationBatch(value,expectedId=null) {
  if(!value||Object.keys(value).length!==6||!UUID.test(value.survey_id||"")||
     (expectedId!==null&&value.survey_id!==expectedId)||
     !Number.isSafeInteger(value.client_count)||value.client_count<1||value.client_count>1000||
     !Array.isArray(value.clients)||value.clients.length!==value.client_count||
     value.rotation_authorized!==false||value.deletion_authorized!==false||
     typeof value.all_reported!=="boolean") throw new Error("Ugyldigt releaseinventar");
  const ids=new Set();
  for(const row of value.clients) {
    if(!row||Object.keys(row).length!==2||!Number.isSafeInteger(row.client_id)||
       row.client_id<1||ids.has(row.client_id)||!Object.hasOwn(INVENTORY_LABELS,row.state))
      throw new Error("Ugyldig klientrapport");
    ids.add(row.client_id);
  }
  if(value.all_reported!==value.clients.every(row=>row.state==="succeeded"))
    throw new Error("Releaseinventarets status stemmer ikke");
  return value;
}

export function validateRotationRegistry(value) {
  if(!value||Object.keys(value).length!==5||!SHA.test(value.registry_fingerprint||"")||
     typeof value.closed_registry!=="boolean"||value.rotation_authorized!==false||
     value.deletion_authorized!==false||!Object.hasOwn(value,"latest_batch"))
    throw new Error("Ugyldig rotationsstatus");
  return {...value,latest_batch:value.latest_batch===null?null:validateRotationBatch(value.latest_batch)};
}

export function rotationBatchPending(batch) {
  return Boolean(batch?.clients.some(row=>["queued","claimed"].includes(row.state)));
}
