// Dedicated build input, never a production router or human authentication route.
import React, {useCallback,useEffect,useState} from "react";
import {createRoot} from "react-dom/client";
import NativeRdpViewer from "../pages/clientdetailspage/remotedesktop/NativeRdpViewer.jsx";
import {installQualificationRdpFocus} from "./nativeRdpFocus.mjs";

const uuid=/^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const token=/^[A-Za-z0-9_-]{43}$/;
function validJob(job) {
  if (location.protocol!=="http:" || location.hostname!=="localhost" || location.pathname!=="/qualification.html"
      || location.search || location.hash || !window.crossOriginIsolated
      || !job || Object.keys(job).sort().join(",")!=="client_id,control_url,physical_display,request_id,session_id,ticket,tunnel_url"
      || !Number.isSafeInteger(job.client_id) || job.client_id<=0 || !uuid.test(job.session_id) || !uuid.test(job.request_id)
      || !token.test(job.ticket) || !job.physical_display || Object.keys(job.physical_display).sort().join(",")!=="height,width"
      || ![job.physical_display.width,job.physical_display.height].every(n=>Number.isSafeInteger(n)&&n>=16&&n<=8192)) return false;
  const control=new URL(job.control_url), tunnel=new URL(job.tunnel_url);
  return [control,tunnel].every(u=>u.protocol==="ws:"&&u.hostname==="localhost"&&u.port
      &&!u.username&&!u.password&&!u.search&&!u.hash)
      &&control.port===tunnel.port&&control.pathname==="/control/"+job.session_id
      &&tunnel.pathname==="/api/remote-desktop/browser/"+job.client_id+"/native-rdp/"+job.session_id+"/ws";
}
function MachineViewer({job,control,admission}) {
  const [message,setMessage]=useState(null);
  useEffect(()=>installQualificationRdpFocus(document,window),[]);
  useEffect(()=>{
    const receive=event=>{
      try {
        const reply=JSON.parse(event.data);
        if (reply.request_id!==job.request_id || reply.type!=="native_rdp_autologin_envelope") throw Error("Invalid reply");
        setMessage(reply);
      } catch {control.close();}
    };
    control.addEventListener("message",receive);
    return ()=>control.removeEventListener("message",receive);
  },[control,job]);
  const request=useCallback(payload=>{
    if (payload.request_id!==job.request_id || control.readyState!==WebSocket.OPEN) return false;
    if (payload.type==="native_rdp_user_activity") return true;
    if (payload.type==="native_rdp_autologin_cancel") {control.close();return true;}
    if (payload.type!=="native_rdp_autologin_request") return false;
    control.send(JSON.stringify(payload));return true;
  },[control,job]);
  return <NativeRdpViewer clientId={job.client_id} sessionId={job.session_id}
    requestAutologin={request} autologinMessage={message} isolatedTransport={admission}
    confirmedDisplay={{clientId:job.client_id,...job.physical_display}}/>;
}
async function start() {
  const response=await fetch("/job.json",{cache:"no-store",credentials:"omit",redirect:"error"});
  if(!response.ok)throw Error("No local job");
  const job=await response.json();
  if(!validJob(job))throw Error("Invalid local job");
  const control=new WebSocket(job.control_url,["planiq-ws-ticket",job.ticket]);
  await new Promise((resolve,reject)=>{
    control.addEventListener("open",resolve,{once:true});
    control.addEventListener("error",reject,{once:true});
  });
  const admission=Object.freeze({requestId:job.request_id,tunnelUrl:job.tunnel_url,ticket:job.ticket});
  createRoot(document.getElementById("root")).render(<MachineViewer job={job} control={control} admission={admission}/>);
}
void start().catch(()=>{document.getElementById("root").textContent="Maskinkvalifikation kunne ikke startes.";});
