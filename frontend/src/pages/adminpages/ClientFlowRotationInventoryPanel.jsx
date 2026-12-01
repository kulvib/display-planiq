import * as React from "react";
import {Accordion,AccordionSummary,AccordionDetails,Alert,Button,Chip,Stack,Typography} from "@mui/material";
import ExpandMoreIcon from "@mui/icons-material/ExpandMore";
import client from "../../api/client";
import {assertActiveAuthSession,getAuthSessionSignal} from "../../api";
import {validateRotationBatch,validateRotationRegistry,rotationBatchPending,INVENTORY_LABELS} from "./clientflowRotationInventory.mjs";

const PATH="/api/clientflow/release-administration/rotation-inventory";

/** Reuse the parent realtime snapshot. Never schedule independent fleet polling. */
export default function ClientFlowRotationInventoryPanel({clients,refreshSignal}) {
  const [expanded,setExpanded]=React.useState(false);
  const [snapshot,setSnapshot]=React.useState(null);
  const [busy,setBusy]=React.useState(false);
  const [error,setError]=React.useState("");
  const [localRefresh,setLocalRefresh]=React.useState(0);
  const actionRef=React.useRef(null);
  const readRef=React.useRef(null);
  const retryRef=React.useRef(null);
  React.useEffect(()=>{
    const auth=getAuthSessionSignal();
    const stop=()=>{actionRef.current?.abort();readRef.current?.abort();retryRef.current=null;};
    auth?.addEventListener("abort",stop,{once:true});
    return ()=>{auth?.removeEventListener("abort",stop);stop();};
  },[]);
  React.useEffect(()=>{
    if(!expanded||busy)return undefined;
    const controller=new AbortController();
    const auth=getAuthSessionSignal();
    if(auth?.aborted)return undefined;
    const stop=()=>controller.abort();
    auth?.addEventListener("abort",stop,{once:true});
    readRef.current=controller;
    setSnapshot(null);
    const read=async()=>{
      try {
        assertActiveAuthSession(controller.signal);
        const {data}=await client.get(PATH,{signal:controller.signal});
        const verified=validateRotationRegistry(data);
        if(!controller.signal.aborted) {
          setSnapshot(verified);
          setError("");
          if(retryRef.current&&(retryRef.current.pin!==verified.registry_fingerprint||
             verified.latest_batch?.survey_id===retryRef.current.id))retryRef.current=null;
        }
      } catch {
        if(!controller.signal.aborted)setError("Releaseinventar kunne ikke hentes.");
      }
    };
    void read();
    return ()=>{controller.abort();auth?.removeEventListener("abort",stop);
      if(readRef.current===controller)readRef.current=null;};
  },[expanded,busy,refreshSignal,localRefresh]);

  const order=async()=>{
    if(!snapshot?.closed_registry||busy||actionRef.current||rotationBatchPending(snapshot.latest_batch))return;
    const auth=getAuthSessionSignal();
    if(auth?.aborted)return;
    const controller=new AbortController();
    const stop=()=>controller.abort();
    auth?.addEventListener("abort",stop,{once:true});
    readRef.current?.abort();
    actionRef.current=controller;
    setBusy(true);setError("");
    try {
      assertActiveAuthSession(controller.signal);
      const pin=snapshot.registry_fingerprint;
      if(retryRef.current?.pin!==pin)retryRef.current={pin,id:globalThis.crypto.randomUUID()};
      const id=retryRef.current.id;
      const {data}=await client.post(PATH,{survey_id:id,expected_registry_fingerprint:pin},{signal:controller.signal});
      const verified=validateRotationBatch(data,id);
      if(!controller.signal.aborted) {
        setSnapshot({...snapshot,latest_batch:verified});
        retryRef.current=null;
      }
    } catch {
      if(!controller.signal.aborted) {
        setSnapshot(null);setError("Inventar kunne ikke bestilles eller bekræftes. Hent status.");
      }
    } finally {
      auth?.removeEventListener("abort",stop);
      if(actionRef.current===controller)actionRef.current=null;
      if(!controller.signal.aborted)setBusy(false);
    }
  };
  const batch=snapshot?.latest_batch;
  const pending=rotationBatchPending(batch);
  const reported=batch?.clients.filter(row=>row.state==="succeeded").length??0;
  const names=new Map(clients.map(row=>[row.id,row.name]));
  return <Accordion disableGutters expanded={expanded} onChange={(_,value)=>setExpanded(value)}
      sx={{border:1,borderColor:"divider",borderRadius:2}}>
    <AccordionSummary expandIcon={<ExpandMoreIcon/>}><Typography fontWeight={850}>Releaseinventar · rotation</Typography></AccordionSummary>
    <AccordionDetails>
      <Stack spacing={1.5}>
        <Stack direction={{xs:"column",sm:"row"}} gap={1} alignItems={{sm:"center"}}>
          <Button variant="contained" disabled={!snapshot?.closed_registry||busy||pending} onClick={()=>void order()}>
            {busy?"Bestiller …":"Indsaml releaseinventar"}
          </Button>
          <Button variant="outlined" disabled={busy} onClick={()=>setLocalRefresh(value=>value+1)}>Hent status</Button>
        </Stack>
        {error&&<Alert severity="error">{error}</Alert>}
        {!snapshot&&!error&&<Typography color="text.secondary">Henter verificeret status …</Typography>}
        {snapshot&&!snapshot.closed_registry&&<Alert severity="warning">Releasepolitikken skal være lukket, før inventar kan bestilles.</Alert>}
        {batch&&<>
          <Stack direction="row" gap={1} flexWrap="wrap" alignItems="center">
            <Chip size="small" variant="outlined" label={reported+" / "+batch.client_count+" rapporter modtaget"}/>
            {pending&&<Chip size="small" label="Indsamling i gang"/>}
          </Stack>
          {batch.all_reported&&<Alert severity="info">Alle rapporter modtaget ved seneste kontrol. Friskhed, historik og låse verificeres igen før rotation.</Alert>}
          <Stack spacing={0.75} sx={{maxHeight:280,overflowY:"auto"}}>
            {batch.clients.map(row=><Stack key={row.client_id} direction="row" alignItems="center" justifyContent="space-between" gap={1}>
              <Typography variant="body2">{names.get(row.client_id)||("Klient #"+row.client_id)}</Typography>
              <Chip size="small" variant="outlined" label={INVENTORY_LABELS[row.state]}
                color={["failed","expired","cancelled"].includes(row.state)?"warning":"default"}/>
            </Stack>)}
          </Stack>
        </>}
        <Typography variant="caption" color="text.secondary">Skrivebeskyttet klientinventar. Ingen release- eller sletningstilladelse.</Typography>
      </Stack>
    </AccordionDetails>
  </Accordion>;
}
