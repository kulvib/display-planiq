// Fixed separately bundled observer. Evaluate in an owned CDP isolated world,
// not in the application's world; compare independently supplied projection.
// Never return raw text, DOM, URL, network values, or a release authority.
import {restrictedControlRows,localMediaDiagnosticRows,formatDiagnosticValue,operationalSystemRows,localSystemUpdateValues,networkConnectionLabel} from "../utils/controlRoomReadValues.mjs";
import {localControlOrigin,validateLocalControlProjection,verifyLocalControlPair} from "./localControlRoomContract.mjs";

function uniqueVisible(key){
  const nodes=document.querySelectorAll('[data-testid="'+key+'"]');
  if(nodes.length!==1)return null;
  const e=nodes[0],style=getComputedStyle(e);
  return e.getClientRects().length&&style.display!=="none"&&style.visibility==="visible"&&
    Number(style.opacity)>0?e:null;
}
// Keep the legacy boolean observer for the installed v1 worker. The v2
// worker consumes this fixed five-domain result in its isolated CDP world.
export function observeDomains(value,url){
  try{
    validateLocalControlProjection(value,value.sequence);
    if(!localControlOrigin(location)||location.href!==url||document.visibilityState!=="visible")return null;
    const root=uniqueVisible("local-control-surface");
    if(!root||root.dataset.phase!=="observed"||root.dataset.sequence!==String(value.sequence))return null;
    const matchesText=(key,expected)=>{
      const e=uniqueVisible(key);
      return Boolean(e&&root.contains(e)&&e.innerText.trim()===String(expected));
    };
    const system=operationalSystemRows({client:value.control,clientOnline:value.control.presence.is_online,
      uptime:value.control.diagnostics.uptime}).every(row=>matchesText("local-control-"+row.proofKey,row.value));
    const updateInventory=localSystemUpdateValues(value.control).every(row=>
      (!row.installedProofKey||matchesText("local-control-"+row.installedProofKey,row.installed))&&
      (!row.targetProofKey||matchesText("local-control-"+row.targetProofKey,row.target)));
    const network=matchesText("machine-local_connection_heading",
      networkConnectionLabel(value.control,value.control.presence.is_online))&&
      ["active_network_type","active_network_ip","active_network_interface"].every(key=>
        matchesText("local-control-"+key,value.private_fields[key].trim()));
    const configuration=[["local-control-kiosk_url",value.private_fields.kiosk_url],
      ["machine-refresh_interval",String(value.control.browser_refresh_interval_sec)]].every(([key,expected])=>{
      const e=uniqueVisible(key);
      return Boolean(e&&root.contains(e)&&e.tagName==="INPUT"&&e.disabled&&e.value===expected);
    });
    const diagnostics=[...restrictedControlRows(value.control),...localMediaDiagnosticRows(value.media)].every(row=>{
      const e=uniqueVisible("machine-"+row.proofKey);
      return Boolean(e&&root.contains(e)&&e.innerText.trim()===formatDiagnosticValue(row.value,row.fallback||"ukendt")&&
        e.dataset.level===(row.level||"neutral"));
    });
    return {system,network,configuration,diagnostics,update_inventory:updateInventory};
  }catch{return null;}
}
export function observe(value,url){
  const domains=observeDomains(value,url);
  return domains!==null&&Object.values(domains).every(item=>item===true);
}
export function pair(first,last){
  try{return verifyLocalControlPair(first,last)===true;}catch{return false;}
}
