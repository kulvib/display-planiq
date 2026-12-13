// Private local-only browser contract, never imported by the public route.
// No generic API, human session, authority or receipt.
import {AUTO_REFRESH_MS,validateReadScope,validateRestrictedControl} from "./machineBrowserReadContract.mjs";

export const LOCAL_CONTROL_PATH="/qualification-control-room.html";
export const LOCAL_CONTROL_READ="/control-projection.json";
export const LOCAL_CONTROL_REFRESH_MS=AUTO_REFRESH_MS;
function require(ok){if(!ok)throw Error("Invalid local Control Room projection");}
function keys(value,expected){
  require(value&&typeof value==="object"&&!Array.isArray(value)&&
    Object.keys(value).sort().join(",")===[...expected].sort().join(","));
}
const stamp=value=>{
  require(typeof value==="string"&&value.length<=64&&/(?:Z|[+-]\d\d:\d\d)$/.test(value)&&Number.isFinite(Date.parse(value)));
  return Date.parse(value);
};
export function localControlOrigin(locationRef){
  return locationRef?.protocol==="http:"&&locationRef.hostname==="localhost"&&
    /^[1-9]\d{0,4}$/.test(locationRef.port)&&Number(locationRef.port)<=65535&&
    locationRef.pathname===LOCAL_CONTROL_PATH&&!locationRef.search&&!locationRef.hash;
}
export function validateLocalControlProjection(value,sequence){
  keys(value,["schema_version","scope","sequence","sampled_at","control","private_fields","media",
    "browser_qualification","physical_qualification","deployment_authorized","promotion_authorized"]);
  require(value.schema_version===2&&value.sequence===sequence&&[1,2].includes(sequence)&&
    ["browser_qualification","physical_qualification","deployment_authorized","promotion_authorized"].every(k=>value[k]===false));
  validateReadScope(value.scope);
  const sampled=stamp(value.sampled_at);
  validateRestrictedControl(value.control,value.scope,value.sampled_at);
  const privateFields=value.private_fields;
  keys(privateFields,["active_network_type","active_network_ip","active_network_interface","kiosk_url"]);
  for(const name of ["active_network_type","active_network_ip","active_network_interface"]){
    const text=privateFields[name];
    require(typeof text==="string"&&text.trim().length>0&&text.length<=255);
  }
  require(typeof privateFields.kiosk_url==="string"&&privateFields.kiosk_url.trim().length>0&&privateFields.kiosk_url.length<=2048);
  for(const time of [value.control.presence.status.status_reported_at,value.control.diagnostics.updated_at,value.control.diagnostics.client_time_utc]){
    require(stamp(time)<=sampled);
  }
  const media=value.media;
  keys(media,["generation_id","generation_state","generation_current","agent_fresh","media_recent",
    "producer_state","last_manifest_at","last_upload_at","agent_reported_at","sequence"]);
  require(typeof media.generation_id==="string"&&media.generation_id.length>0&&media.generation_id.length<=128&&
    media.generation_state==="running"&&media.producer_state==="running"&&
    media.generation_current===true&&media.agent_fresh===true&&media.media_recent===true&&
    Number.isSafeInteger(media.sequence)&&media.sequence>=0&&stamp(media.last_manifest_at)<=stamp(media.last_upload_at));
  for(const time of [media.last_manifest_at,media.last_upload_at]){
    require(sampled-stamp(time)>=0&&sampled-stamp(time)<=45000);
  }
  require(sampled-stamp(media.agent_reported_at)>=0&&sampled-stamp(media.agent_reported_at)<=120000);
  return value;
}
export function verifyLocalControlPair(first,last){
  validateLocalControlProjection(first,1);validateLocalControlProjection(last,2);
  require(Object.keys(first.scope).every(k=>first.scope[k]===last.scope[k])&&
    first.control.client_version===last.control.client_version&&
    stamp(last.sampled_at)-stamp(first.sampled_at)>=LOCAL_CONTROL_REFRESH_MS&&
    stamp(last.control.presence.status.status_reported_at)>stamp(first.control.presence.status.status_reported_at)&&
    stamp(last.control.diagnostics.updated_at)>stamp(first.control.diagnostics.updated_at)&&
    stamp(last.control.diagnostics.client_time_utc)>stamp(first.control.diagnostics.client_time_utc)&&
    first.media.generation_id===last.media.generation_id&&last.media.sequence>first.media.sequence&&
    stamp(last.media.last_manifest_at)>stamp(first.media.last_manifest_at)&&
    stamp(last.media.last_upload_at)>stamp(first.media.last_upload_at));
  return true;
}
export class LocalControlPending extends Error {}

export async function readLocalControlProjection(sequence,{locationRef=location,transport=fetch,signal}={}){
  require(localControlOrigin(locationRef));
  const address=locationRef.origin+LOCAL_CONTROL_READ;
  const response=await transport(address,{method:"GET",credentials:"omit",cache:"no-store",
    redirect:"error",mode:"same-origin",headers:{Accept:"application/json"},
    signal:signal?AbortSignal.any([signal,AbortSignal.timeout(10000)]):AbortSignal.timeout(10000)});
  if(sequence===2&&response.status===409&&response.url===address){
    await response.body?.cancel();
    throw new LocalControlPending("Fresh measured telemetry pending");
  }
  if(response.status!==200||response.url!==address||
      !/^application\/json(?:\s*;|$)/i.test(response.headers.get("content-type")||"")||!response.body){
    await response.body?.cancel();
    throw Error("Local projection unavailable");
  }
  const reader=response.body.getReader();const decoder=new TextDecoder("utf-8",{fatal:true});
  let text="",size=0;
  try{
    for(;;){
      const {done,value}=await reader.read();
      if(done)break;
      size+=value.byteLength;require(size<=16384);
      text+=decoder.decode(value,{stream:true});
    }
    text+=decoder.decode();
  }finally{await reader.cancel();reader.releaseLock();}
  return validateLocalControlProjection(JSON.parse(text),sequence);
}


// Normal presence pings are 15s, but measured durable Status checkpoints
// are normally 60s. Keep the 20s automatic refresh trigger; a pending
// second read may wait, boundedly, for independently advanced telemetry.
export async function readLocalControlRefresh({signal,read=readLocalControlProjection,
  wait=ms=>new Promise(resolve=>setTimeout(resolve,ms))}={}){
  const limit=AbortSignal.timeout(90000);
  const bounded=signal?AbortSignal.any([signal,limit]):limit;
  for(let attempt=0;attempt<16;attempt++){
    bounded.throwIfAborted();
    try{return await read(2,{signal:bounded});}
    catch(error){
      if(!(error instanceof LocalControlPending)||attempt===15)throw error;
    }
    await wait(5000);
  }
  throw Error("Measured refresh unavailable");
}
