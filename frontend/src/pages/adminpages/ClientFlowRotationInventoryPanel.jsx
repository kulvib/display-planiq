import * as React from "react";
import {Accordion,AccordionSummary,AccordionDetails,Alert,Chip,Stack,Typography} from "@mui/material";
import ExpandMoreIcon from "@mui/icons-material/ExpandMore";
import client from "../../api/client";
import {assertActiveAuthSession,getAuthSessionSignal} from "../../api";
import {validateRotationRegistry,rotationBatchPending,INVENTORY_LABELS} from "./clientflowRotationInventory.mjs";

const PATH="/api/clientflow/release-administration/rotation-inventory";

/** Read-only diagnostic view. The server independently maintains evidence. */
export default function ClientFlowRotationInventoryPanel({clients,refreshSignal}) {
  const [expanded,setExpanded]=React.useState(false);
  const [snapshot,setSnapshot]=React.useState(null);
  const [error,setError]=React.useState("");
  React.useEffect(()=>{
    if(!expanded)return undefined;
    const controller=new AbortController();
    const auth=getAuthSessionSignal();
    if(auth?.aborted)return undefined;
    const stop=()=>controller.abort();
    auth?.addEventListener("abort",stop,{once:true});
    const read=async()=>{
      try {
        assertActiveAuthSession(controller.signal);
        const {data}=await client.get(PATH,{signal:controller.signal});
        const verified=validateRotationRegistry(data);
        if(!controller.signal.aborted){setSnapshot(verified);setError("");}
      } catch {
        if(!controller.signal.aborted){setSnapshot(null);setError("Releaseinventar kunne ikke verificeres.");}
      }
    };
    void read();
    return ()=>{controller.abort();auth?.removeEventListener("abort",stop);};
  },[expanded,refreshSignal]);

  const batch=snapshot?.latest_batch;
  const pending=rotationBatchPending(batch);
  const reported=batch?.clients.filter(row=>row.state==="succeeded").length??0;
  const names=new Map(clients.map(row=>[row.id,row.name]));
  return <Accordion disableGutters expanded={expanded} onChange={(_,value)=>setExpanded(value)}
      sx={{border:1,borderColor:"divider",borderRadius:2}}>
    <AccordionSummary expandIcon={<ExpandMoreIcon/>}><Typography fontWeight={850}>Releaseinventar · automatisk</Typography></AccordionSummary>
    <AccordionDetails>
      <Stack spacing={1.5}>
        {error&&<Alert severity="warning">{error}</Alert>}
        {!snapshot&&!error&&<Typography color="text.secondary">Henter status …</Typography>}
        {snapshot&&!batch&&<Typography color="text.secondary">Afventer automatisk indsamling ved lukket standardrelease.</Typography>}
        {batch&&<>
          <Stack direction="row" gap={1} flexWrap="wrap" alignItems={{sm:"center"}}>
            <Chip size="small" variant="outlined" label={reported+" / "+batch.client_count+" rapporter modtaget"}/>
            {pending&&<Chip size="small" label="Indsamling i gang"/>}
          </Stack>
          {batch.all_reported&&<Alert severity="info">Alle rapporter modtaget ved seneste kontrol. Backend genverificerer friskhed og historik.</Alert>}
          <Stack spacing={0.75} sx={{maxHeight:280,overflowY:"auto"}}>
            {batch.clients.map(row=><Stack key={row.client_id} direction="row" alignItems="center" justifyContent="space-between" gap={1}>
              <Typography variant="body2">{names.get(row.client_id)||("Klient #"+row.client_id)}</Typography>
              <Chip size="small" variant="outlined" label={INVENTORY_LABELS[row.state]}
                color={["failed","expired","cancelled"].includes(row.state)?"warning":"default"}/>
            </Stack>)}
          </Stack>
        </>}
        <Typography variant="caption" color="text.secondary">Systemet indsamler automatisk. Ingen release- eller sletningstilladelse. Ingen handling kræves her.</Typography>
      </Stack>
    </AccordionDetails>
  </Accordion>;
}
