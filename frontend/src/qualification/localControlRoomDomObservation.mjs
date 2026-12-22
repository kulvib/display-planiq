// Fixed separately bundled observer. Evaluate in an owned CDP isolated world,
// not in the application's world; compare independently supplied projection.
// Never return raw text, DOM, URL, network values, or a release authority.
import {restrictedControlRows,localMediaDiagnosticRows,formatDiagnosticValue,operationalSystemRows,localSystemUpdateValues} from "../utils/controlRoomReadValues.mjs";
import {localControlOrigin,validateLocalControlProjection,verifyLocalControlPair} from "./localControlRoomContract.mjs";

function uniqueVisible(key){
  const nodes=document.querySelectorAll('[data-testid="'+key+'"]');
  if(nodes.length!==1)return null;
  const e=nodes[0],style=getComputedStyle(e);
  return e.getClientRects().length&&style.display!=="none"&&style.visibility==="visible"&&
    Number(style.opacity)>0?e:null;
}
export function observe(value,url){
  try{
    validateLocalControlProjection(value,value.sequence);
    if(!localControlOrigin(location)||location.href!==url||document.visibilityState!=="visible")return false;
    const root=uniqueVisible("local-control-surface");
    if(!root||root.dataset.phase!=="observed"||root.dataset.sequence!==String(value.sequence))return false;
    for(const row of [...restrictedControlRows(value.control),...localMediaDiagnosticRows(value.media)]){
      const e=uniqueVisible("machine-"+row.proofKey);
      if(!e||!root.contains(e)||e.innerText.trim()!==formatDiagnosticValue(row.value,row.fallback||"ukendt")||
        e.dataset.level!==(row.level||"neutral"))return false;
    }
    const rows=operationalSystemRows({client:value.control,clientOnline:value.control.presence.is_online,
      uptime:value.control.diagnostics.uptime});
    for(const row of localSystemUpdateValues(value.control)){
      if(row.installedProofKey)rows.push({proofKey:row.installedProofKey,value:row.installed});
      if(row.targetProofKey)rows.push({proofKey:row.targetProofKey,value:row.target});
    }
    for(const row of rows){
      const e=uniqueVisible("local-control-"+row.proofKey);
      if(!e||!root.contains(e)||e.innerText.trim()!==String(row.value))return false;
    }
    for(const key of ["active_network_type","active_network_ip","active_network_interface"]){
      const e=uniqueVisible("local-control-"+key);
      if(!e||!root.contains(e)||e.innerText.trim()!==value.private_fields[key].trim())return false;
    }
    for(const [key,expected] of [["local-control-kiosk_url",value.private_fields.kiosk_url],
      ["machine-refresh_interval",String(value.control.browser_refresh_interval_sec)]]){
      const e=uniqueVisible(key);
      if(!e||!root.contains(e)||e.tagName!=="INPUT"||!e.disabled||e.value!==expected)return false;
    }
    return true;
  }catch{return false;}
}
export function pair(first,last){
  try{return verifyLocalControlPair(first,last)===true;}catch{return false;}
}
