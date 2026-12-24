// Isolated build entry, not a production route or human login.
// The actual agent owns every credential and the dedicated local adapter.
import React,{useEffect,useLayoutEffect,useRef,useState} from "react";
import {createRoot} from "react-dom/client";
import Hls from "hls.js";
import {createCoordinatedRequestLane,createCoordinatedMediaLoader,
  createCoordinatedContactRetry,createCoordinatedRecoveryBudget,isCoordinatedMediaUnavailable
} from "./coordinatedRequestLane.mjs";
import useDesktopLivestreamSession from "../pages/clientdetailspage/useDesktopLivestreamSession.js";
import {createLivestreamViewerLease,createHlsReserveController} from "../pages/clientdetailspage/livestreamBrowserTiming.mjs";
import {bindLivestreamFrameObservation,LIVE_FRAME_MAX_AGE_MS} from "../pages/clientdetailspage/livestreamFrameObservation.mjs";
import DesktopLivestreamRestartOverlay from "../pages/clientdetailspage/DesktopLivestreamRestartOverlay.jsx";

import {captureRestartFrame} from "./coordinatedRestart.mjs";

const VIEWER=/^cf-viewer-v3-[a-f0-9]{32}-[a-f0-9]{32}$/;
const GENERATION=/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const PRESENCE=/^desktop_(visible|hidden):[0-9]{1,9}$/;
const LEAVE=new Set(["desktop_hidden_timeout","desktop_absolute_timeout","qualification_closed"]);
function localDocument(){
  return location.protocol==="http:"&&location.hostname==="localhost"&&Boolean(location.port)&&
    location.pathname==="/coordinated-livestream.html"&&!location.search&&!location.hash&&
    !location.username&&!location.password&&window.crossOriginIsolated;
}
async function request(operation,id,source){
  if(!localDocument()||!VIEWER.test(id)||
      !(operation==="heartbeat"&&PRESENCE.test(source)||operation==="leave"&&LEAVE.has(source)))
    throw Error("Invalid local viewer request");
  const response=await fetch("/coordinated/viewer",{method:"POST",credentials:"omit",redirect:"error",
    cache:"no-store",headers:{"Content-Type":"application/json"},
    body:JSON.stringify({operation,viewer_id:id,source}),signal:AbortSignal.timeout(8000)});
  if(!response.ok||response.url!==location.origin+"/coordinated/viewer"||
      !/^application\/json(?:;|$)/i.test(response.headers.get("content-type")||""))
    throw Error("Local viewer unavailable");
  const raw=await response.text();
  if(raw.length>1024)throw Error("Local viewer response exceeds bound");
  const value=JSON.parse(raw);
  if(!value||value.viewer_id!==id)throw Error("Local viewer identity differs");
  if(operation==="leave"){
    if(Object.keys(value).sort().join(",")!=="retired,viewer_id"||value.retired!==true)
      throw Error("Local retirement differs");
  }else if(Object.keys(value).sort().join(",")!=="generation_id,generation_state,viewer_id"||
      !(value.generation_id===null&&value.generation_state===null||
        GENERATION.test(value.generation_id)&&["starting","running"].includes(value.generation_state))){
    throw Error("Local generation differs");
  }
  return value;
}

function CoordinatedLivestream(){
  const video=useRef(null),leaseRef=useRef(null),retireRef=useRef(null);
  const [lane]=useState(()=>createCoordinatedRequestLane());
  const [staleRecovery]=useState(()=>createCoordinatedRecoveryBudget());
  const [contact,setContact]=useState(null);
  const [observed,setObserved]=useState(null);
  const [restartFrame,setRestartFrame]=useState(null);
  const [recovery,setRecovery]=useState(0);
  const [contactFailed,setContactFailed]=useState(false);
  const [failed,setFailed]=useState(false);
  const desktop=useDesktopLivestreamSession(true,"coordinated",true,
    reason=>retireRef.current?.(reason));
  const {active,expired,revision,canView,viewerId,presenceSource,restart}=desktop;

  useEffect(()=>{
    if(!active)return undefined;
    let disposed=false,ready=false;
    const contactRetry=createCoordinatedContactRetry();
    const lease=createLivestreamViewerLease({
      makeId:viewerId,lateSource:"qualification_closed",
      leave:(id,source)=>lane.enqueue("control",()=>request("leave",id,source)).promise
    });
    leaseRef.current=lease;
    function retire(reason){
      // Capture the actual final decoded frame before tearing down hls.js.
      // Never reuse a frame from the first lease or a previous viewing period.
      setRestartFrame(reason==="desktop_absolute_timeout"?captureRestartFrame(video.current):null);
      lease.retire(LEAVE.has(reason)?reason:"qualification_closed");
      setContact(null);
      setObserved(null);
    }
    retireRef.current=retire;
    function beat(transition=false,fast=false){
      if(disposed||!canView(revision)||document.visibilityState==="hidden"&&!transition)return;
      if(document.visibilityState!=="hidden")lease.activate();
      const source=presenceSource();
      void lease.heartbeat(id=>lane.enqueue("control",()=>{
        if(disposed||!canView(revision))throw Error("Coordinated viewing period ended");
        if(fast)contactRetry.fastDispatched();
        return request("heartbeat",id,source);
      }).promise,value=>{
        if(disposed||!canView(revision))return;
        ready=value.generation_state==="running";
        contactRetry.success();
        setContact(value);
        // A live lease does not prove that the media player recovered.
        setContactFailed(false);
      },()=>{if(!disposed){contactRetry.failure();setContactFailed(true);}},{replace:transition});
    }
    const change=()=>{beat(true);lane.wake();};
    const focus=()=>beat();
    const pagehide=()=>retire("qualification_closed");
    if(document.visibilityState==="visible")beat();
    const pendingTimer=window.setInterval(()=>{if(contactRetry.fastDue(ready))beat(false,true);},3000);
    const heartbeatTimer=window.setInterval(()=>{if(contactRetry.regularDue(ready))beat();},25000);
    document.addEventListener("visibilitychange",change);
    window.addEventListener("focus",focus);
    window.addEventListener("pagehide",pagehide);
    return ()=>{
      disposed=true;
      window.clearInterval(pendingTimer);
      window.clearInterval(heartbeatTimer);
      document.removeEventListener("visibilitychange",change);
      window.removeEventListener("focus",focus);
      window.removeEventListener("pagehide",pagehide);
      lease.retire("qualification_closed");
      if(leaseRef.current===lease){leaseRef.current=null;retireRef.current=null;}
    };
  },[active,revision,canView,viewerId,presenceSource,lane]);

  const id=contact?.viewer_id;
  const generation=contact?.generation_id;
  const running=contact?.generation_state==="running";
  // An external CDP reader can observe the expired DOM immediately after
  // commit. Retire the video in that commit, before any passive effect.
  useLayoutEffect(()=>{
    if(!active||!running||!id||!generation||!canView(revision))return undefined;
    setFailed(false); // New player instance, not a periodic heartbeat.
    if(!Hls.isSupported()){setFailed(true);return undefined;}
    const element=video.current;
    let disposed=false;
    const observer=bindLivestreamFrameObservation(element,{
      maxFrameAgeMs:LIVE_FRAME_MAX_AGE_MS,onObservation:value=>{if(!disposed)setObserved(value);}
    });
    const defaults=Hls.DefaultConfig;
    // Start three segments behind the live edge so the existing two-segment
    // reserve can fill without waiting for another production cycle.
    // After an unavailable local load only our bounded recovery may restart.
    const singleAttempt=policy=>({default:{...policy.default,errorRetry:null,timeoutRetry:null}});
    const mediaRoot="/coordinated/media/"+id+"/";
    const Loader=createCoordinatedMediaLoader(defaults.loader,lane,{
      mediaPrefix:location.origin+mediaRoot+"g-"+generation+"-segment-"
    });
    const hls=new Hls({enableWorker:true,lowLatencyMode:false,liveSyncDurationCount:3,
      loader:Loader,
      manifestLoadPolicy:singleAttempt(defaults.manifestLoadPolicy),
      playlistLoadPolicy:singleAttempt(defaults.playlistLoadPolicy),
      fragLoadPolicy:singleAttempt(defaults.fragLoadPolicy),
      initialLiveManifestSize:3,maxBufferLength:12,maxMaxBufferLength:32,backBufferLength:12,
      maxLiveSyncPlaybackRate:1});
    const reserve=createHlsReserveController(element,{recoverDisjointRefill:true});
    let recovering=false;
    const recover=()=>{
      if(disposed)return false;
      if(recovering)return true;
      if(staleRecovery.claim(id+generation+presenceSource(),
          document.visibilityState==="visible"&&canView(revision))){
        recovering=true;
        setRecovery(value=>value+1);
        return true;
      }
      setFailed(true);
      return false;
    };
    reserve.bindLiveVisibility(hls,document,Hls.Events.LEVEL_UPDATED,{onFailure:recover});
    hls.on(Hls.Events.BUFFER_APPENDED,()=>reserve.pump());
    hls.on(Hls.Events.MANIFEST_PARSED,()=>reserve.pump());
    hls.on(Hls.Events.FRAG_BUFFERED,()=>{
      if(!disposed&&document.visibilityState==="visible")Loader.buffered();
    });
    hls.on(Hls.Events.LEVEL_UPDATED,(_event,data)=>{
      if(!disposed&&document.visibilityState==="visible")Loader.playlist(data?.details);
      reserve.setTargetDuration(data?.details?.targetduration);
    });
    const mediaUrl=mediaRoot+"index.m3u8";
    hls.on(Hls.Events.ERROR,(_event,data)=>{
      if(!data?.fatal||disposed)return;
      // A stale local fragment response is not authority to fetch expired
      // bytes. Reopen from a fresh playlist, preserving the same lease and
      // absolute deadline. Other fatal errors remain failures.
      if(isCoordinatedMediaUnavailable(data,Hls.ErrorDetails)){
        recover();
        return;
      }
      setFailed(true);
    });
    // Preserve the viewer/generation and the already decoded buffer while
    // hidden. Stop background media traffic, not the server viewing period.
    // The reserve controller observes visibility first and can recover/seek
    // against a fresh playlist. A healthy warm switch also needs loading on.
    const visibility=()=>{
      if(document.visibilityState==="hidden"){Loader.reset();hls.stopLoad();}
      else if(!hls.loadingEnabled){
        if(!hls.levels.length)hls.loadSource(mediaUrl);
        else hls.startLoad(-1);
      }
      lane.wake();
    };
    document.addEventListener("visibilitychange",visibility);
    hls.on(Hls.Events.MEDIA_ATTACHED,()=>{
      if(!disposed){
        hls.loadSource(mediaUrl);
        if(document.visibilityState==="hidden"){Loader.reset();hls.stopLoad();}
      }
    });
    element.muted=true;element.playsInline=true;
    hls.attachMedia(element);
    return ()=>{
      disposed=true;
      document.removeEventListener("visibilitychange",visibility);
      observer.dispose();reserve.dispose();hls.destroy();Loader.reset();
      element.pause();element.removeAttribute("src");element.load();
      setObserved(null);
    };
  },[active,running,id,generation,revision,recovery,canView,presenceSource,lane,staleRecovery]);

  const phase=expired?"expired":!active?"inactive":(contactFailed||failed)?"failed":
    observed?.progressed?"playing":"waiting";
  return <main data-testid="coordinated-livestream" data-phase={phase}
    data-viewer-id={active&&id||""} data-generation-id={active&&generation||""}
    style={{position:"relative",width:"100vw",height:"100vh",background:"#000",overflow:"hidden"}}>
    <video id="coordinated-video" ref={video} muted playsInline
      style={{width:"100%",height:"100%",objectFit:"contain"}}/>
    {expired&&<DesktopLivestreamRestartOverlay frame={restartFrame}
      onRestart={()=>{if(restart()){setRestartFrame(null);setFailed(false);setContact(null);setObserved(null);}}}/>}
  </main>;
}
if(localDocument()){
  createRoot(document.getElementById("root")).render(<CoordinatedLivestream/>);
}
