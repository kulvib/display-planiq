// Non-public build entry. Local rendering only; no live admission yet.
import React,{useEffect,useState} from "react";
import {createRoot} from "react-dom/client";
import {Box,Grid,Stack,Typography} from "@mui/material";
import {ControlRoomDiagnosticRow,BrowserRefreshIntervalField,ActiveNetworkFields,KioskUrlField,NetworkConnectionHeading,ControlRoomSystemOperationalRows,ControlRoomUpdateValues}
  from "../pages/clientdetailspage/ControlRoomReadPrimitives";
import {restrictedControlRows,localMediaDiagnosticRows,localSystemUpdateValues} from "../utils/controlRoomReadValues.mjs";
import {localControlOrigin,readLocalControlProjection,readLocalControlRefresh,verifyLocalControlPair,LOCAL_CONTROL_REFRESH_MS} from "./localControlRoomContract.mjs";

function LocalControlRoom(){
  const [state,setState]=useState({phase:"waiting",sample:null});
  useEffect(()=>{
    const controller=new AbortController();
    let timer=null,retired=false;
    const retire=()=>{
      if(retired)return;
      retired=true;controller.abort();clearTimeout(timer);
      setState({phase:"denied",sample:null});
    };
    const onVisibility=()=>{if(document.visibilityState!=="visible")retire();};
    document.addEventListener("visibilitychange",onVisibility);
    const run=async()=>{
      try{
        if(!localControlOrigin(location)||document.visibilityState!=="visible")throw Error("Local view unavailable");
        const first=await readLocalControlProjection(1,{signal:controller.signal});
        if(retired)return;
        setState({phase:"observed",sample:first});
        timer=setTimeout(async()=>{
          try{
            if(retired||document.visibilityState!=="visible")throw Error("Local refresh unavailable");
            const last=await readLocalControlRefresh({signal:controller.signal});
            if(retired)return;
            verifyLocalControlPair(first,last);
            setState({phase:"observed",sample:last});
          }catch{retire();}
        },LOCAL_CONTROL_REFRESH_MS);
      }catch{retire();}
    };
    void run();
    return ()=>{
      retired=true;controller.abort();clearTimeout(timer);
      document.removeEventListener("visibilitychange",onVisibility);
    };
  },[]);
  const sample=state.sample,control=sample?.control;
  return <Box data-testid="local-control-surface" data-phase={state.phase}
    data-sequence={sample?.sequence??0} sx={{maxWidth:960,mx:"auto",p:3,color:"#f8fafc"}}>
    <Stack spacing={2}>
      <Typography variant="h5">ClientFlow · Lokal læsekvalifikation</Typography>
      {control&&<>
        <ControlRoomSystemOperationalRows client={control} clientOnline={control.presence.is_online}
          uptime={control.diagnostics.uptime} observe/>
        {localSystemUpdateValues(control).map(row=><ControlRoomUpdateValues
          key={row.installedProofKey||row.targetProofKey} {...row} statusColor="#f8fafc"/>)}
        <Grid container spacing={1}>
          {[...restrictedControlRows(control),...localMediaDiagnosticRows(sample.media)].map(row=><ControlRoomDiagnosticRow key={row.proofKey} row={row} level={row.level}/>)}
        </Grid>
        <NetworkConnectionHeading client={control} clientOnline={control.presence.is_online} proofKey="local_connection_heading"/>
        <ActiveNetworkFields client={sample.private_fields} observe/>
        <KioskUrlField value={sample.private_fields.kiosk_url} disabled observe/>
        <BrowserRefreshIntervalField value={String(control.browser_refresh_interval_sec)} disabled proofKey="refresh_interval"/>
      </>}
    </Stack>
  </Box>;
}
createRoot(document.getElementById("root")).render(<LocalControlRoom/>);
