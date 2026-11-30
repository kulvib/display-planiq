import * as React from "react";
import {Accordion,AccordionSummary,AccordionDetails,Alert,Button,MenuItem,Stack,TextField,Typography} from "@mui/material";
import ExpandMoreIcon from "@mui/icons-material/ExpandMore";
import client from "../../api/client";
import {getAuthSessionSignal,assertActiveAuthSession} from "../../api";
import {CHECK_LABELS,validateRollbackPreview} from "./clientflowRollbackPreview.mjs";

export default function ClientFlowRollbackPanel({clients}) {
  const [id,setId]=React.useState("");
  const [review,setReview]=React.useState(null);
  const [busy,setBusy]=React.useState(false);
  const [error,setError]=React.useState("");
  const pending=React.useRef(null);
  React.useEffect(()=>()=>pending.current?.abort(),[]);
  const selected=clients.find(row=>String(row.id)===id);
  const lookup=async()=>{
    if(!selected||pending.current)return;
    const controller=new AbortController();
    const auth=getAuthSessionSignal();
    if(auth?.aborted)return;
    const stop=()=>controller.abort();
    auth?.addEventListener("abort",stop,{once:true});
    pending.current=controller;setReview(null);setBusy(true);setError("");
    try {
      assertActiveAuthSession(auth);
      const {data}=await client.get("/api/clientflow/release-administration/rollback/clients/"+selected.id+"/preview",{signal:controller.signal});
      if(!controller.signal.aborted)setReview(validateRollbackPreview(data,selected.id));
    } catch {
      if(!controller.signal.aborted)setError("Rollbackreview kunne ikke verificeres.");
    } finally {
      auth?.removeEventListener("abort",stop);
      if(pending.current===controller)pending.current=null;
      if(!controller.signal.aborted)setBusy(false);
    }
  };
  return <Accordion disableGutters sx={{border:1,borderColor:"divider",borderRadius:2}}>
    <AccordionSummary expandIcon={<ExpandMoreIcon/>}><Typography fontWeight={850}>Rollback</Typography></AccordionSummary>
    <AccordionDetails><Stack spacing={1.5}>
      <Stack direction={{xs:"column",sm:"row"}} gap={1}>
        <TextField select size="small" fullWidth label="Klient" value={selected?id:""} disabled={busy}
          onChange={event=>{setId(event.target.value);setReview(null);setError("");}}>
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
        <Alert severity="info">Kun kontrol. Lokal forgænger og udførelsesautorisation er endnu ikke verificeret. Ingen rollback er bestilt.</Alert>
      </>}
    </Stack></AccordionDetails>
  </Accordion>;
}
