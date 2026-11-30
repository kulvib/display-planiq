import * as React from "react";
import {Accordion,AccordionSummary,AccordionDetails,Alert,Button,Checkbox,FormControlLabel,MenuItem,Stack,TextField,Typography} from "@mui/material";
import ExpandMoreIcon from "@mui/icons-material/ExpandMore";
import client from "../../api/client";
import {getAuthSessionSignal,assertActiveAuthSession} from "../../api";
import {CHECK_LABELS,validateRollbackPreview,validateRollbackPreparation,canPrepareRollback} from "./clientflowRollbackPreview.mjs";
const PATH="/api/clientflow/release-administration/rollback/clients/";

export default function ClientFlowRollbackPanel({clients}) {
  const [id,setId]=React.useState("");
  const [review,setReview]=React.useState(null);
  const [preparation,setPreparation]=React.useState(null);
  const [password,setPassword]=React.useState("");
  const [confirmed,setConfirmed]=React.useState(false);
  const [busy,setBusy]=React.useState(false);
  const [error,setError]=React.useState("");
  const pending=React.useRef(null);
  React.useEffect(()=>{
    const auth=getAuthSessionSignal();
    const stop=()=>{pending.current?.abort();setPassword("");};
    auth?.addEventListener("abort",stop,{once:true});
    return ()=>{auth?.removeEventListener("abort",stop);pending.current?.abort();};
  },[]);
  const selected=clients.find(row=>String(row.id)===id);
  const run=async fn=>{
    if(!selected||pending.current)return;
    const controller=new AbortController();
    const auth=getAuthSessionSignal();
    if(auth?.aborted)return;
    const stop=()=>controller.abort();
    auth?.addEventListener("abort",stop,{once:true});
    pending.current=controller;setBusy(true);setError("");
    try {
      assertActiveAuthSession(auth);
      await fn(controller.signal);
    } catch {
      if(!controller.signal.aborted){setReview(null);setPreparation(null);setError("Rollbackstatus kunne ikke verificeres. Hent status igen.");}
    } finally {
      auth?.removeEventListener("abort",stop);
      if(pending.current===controller)pending.current=null;
      if(!controller.signal.aborted)setBusy(false);
    }
  };
  const lookup=()=>void run(async signal=>{
    setReview(null);setPreparation(null);setPassword("");setConfirmed(false);
    const base=PATH+selected.id;
    const {data}=await client.get(base+"/preparations",{signal});
    if(data?.rollback_authorized!==false||typeof data.preparation_enabled!=="boolean")throw new Error("Invalid preparation status");
    const operation=data.operation===null?null:validateRollbackPreparation(data.operation,selected.id);
    const result=await client.get(base+"/preview",{signal});
    if(!signal.aborted){setPreparation({...data,operation});setReview(validateRollbackPreview(result.data,selected.id));}
  });
  const action=(event,cancel)=>{
    event.preventDefault();
    if(!selected||busy||!confirmed||!password)return;
    const operation=preparation?.operation;
    if(cancel?(!operation||operation.request.client_id!==selected.id||operation.state==="cancelled"):
       (!review||review.client_id!==selected.id||!canPrepareRollback(review,preparation)))return;
    const body=cancel?{request_sha256:operation.request_sha256,confirmed:true,password}:
      {source_id:review.source.target_release_id,target_id:review.target.target_release_id,confirmed:true,password};
    setPassword("");setConfirmed(false);
    void run(async signal=>{
      try {
        const path=PATH+selected.id+"/preparations"+(cancel?"/"+operation.request.operation_id+"/cancel":"");
        const {data}=await client.post(path,body,{signal});
        const verified=validateRollbackPreparation(data,selected.id);
        if(cancel&&(verified.state!=="cancelled"||verified.request.operation_id!==operation.request.operation_id||
            verified.request_sha256!==operation.request_sha256))throw new Error("Cancellation differs");
        if(!cancel&&(verified.request.source.target_release_id!==body.source_id||
            verified.request.target.target_release_id!==body.target_id))throw new Error("Preparation differs");
        if(!signal.aborted)setPreparation(previous=>({...previous,operation:verified}));
      } finally {body.password="";}
    });
  };
  const operation=preparation?.operation;
  const active=operation&&operation.state!=="cancelled";
  const canPrepare=canPrepareRollback(review,preparation);
  return <Accordion disableGutters sx={{border:1,borderColor:"divider",borderRadius:2}}>
    <AccordionSummary expandIcon={<ExpandMoreIcon/>}><Typography fontWeight={850}>Rollback</Typography></AccordionSummary>
    <AccordionDetails><Stack spacing={1.5}>
      <Stack direction={{xs:"column",sm:"row"}} gap={1}>
        <TextField select size="small" fullWidth label="Klient" value={selected?id:""} disabled={busy}
          onChange={event=>{setId(event.target.value);setReview(null);setPreparation(null);setError("");setPassword("");setConfirmed(false);}}>
          <MenuItem value="">Vælg klient</MenuItem>
          {clients.map(row=><MenuItem key={row.id} value={String(row.id)}>{row.name}</MenuItem>)}
        </TextField>
        <Button variant="outlined" disabled={!selected||busy} onClick={lookup}>Kontrollér rollback</Button>
      </Stack>
      {error&&<Alert severity="error">{error}</Alert>}
      {review&&selected?.id===review.client_id&&<>
        {review.source&&<Typography>Registreret overgang: {review.source.target_version} → {review.target.target_version}</Typography>}
        {review.checks.map(check=><Typography key={check.id} variant="body2" color={check.verified?"success.main":"warning.main"}>
          {check.verified?"Verificeret":"Ikke verificeret"} · {CHECK_LABELS[check.id]}
        </Typography>)}
        <Alert severity="info">Rollbackudførelse er ikke aktiveret. Ingen signeret tilladelse udleveres.</Alert>
        {operation&&<Alert severity={active?"warning":"info"}>
          {operation.state==="requested"?"Klargøring bestilt. Afventer klientens lokale observation.":operation.state==="prepared"?
          "Klienten har rapporteret lokal klargøring og installationsreservation.":"Centralt annulleret. Lokal frigivelse er endnu ikke verificeret."}
        </Alert>}
        {(canPrepare||active)&&<Stack component="form" spacing={1.5} onSubmit={event=>action(event,!!active)}>
          <FormControlLabel control={<Checkbox checked={confirmed} disabled={busy} onChange={event=>setConfirmed(event.target.checked)}/>}
            label={active?"Annullér kun klargøringen. Ingen tvungen lokal oplåsning.":"Klargør den viste rollback. Ingen release aktiveres."}/>
          <TextField type="password" autoComplete="current-password" label="Genbekræft adgangskode" value={password}
            disabled={busy} onChange={event=>setPassword(event.target.value)}/>
          <Button type="submit" variant="contained" disabled={busy||!confirmed||!password}>
            {active?"Annullér klargøring":"Klargør rollback"}
          </Button>
        </Stack>}
      </>}
    </Stack></AccordionDetails>
  </Accordion>;
}
