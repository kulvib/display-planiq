import * as React from "react";
import { Alert, Box, Button, Checkbox, Dialog, DialogActions, DialogContent, DialogTitle, FormControlLabel, MenuItem, Paper, Stack, TextField, Typography } from "@mui/material";
import client from "../../api/client";
import {eligibleQualificationClients, validateQualificationPreview, verifyQualificationOrder} from "./clientflowQualification.mjs";

const PATH = "/api/clientflow/standard-deployments/qualification";

export default function ClientFlowQualificationPanel({status,onPrepared}) {
  const candidates = eligibleQualificationClients(status);
  const [selected,setSelected] = React.useState("");
  const [intent,setIntent] = React.useState(null);
  const [password,setPassword] = React.useState("");
  const [consoleReady,setConsoleReady] = React.useState(false);
  const [busy,setBusy] = React.useState(false);
  const [error,setError] = React.useState("");
  const [result,setResult] = React.useState(null);
  const request = React.useRef(null);
  const mounted = React.useRef(false);
  React.useEffect(()=>{mounted.current=true;return()=>{mounted.current=false;request.current?.abort();};},[]);
  const selectedClient = candidates.find(row=>String(row.id)===selected);
  const close = () => {if(!busy){setIntent(null);setPassword("");setConsoleReady(false);}};
  const review = async () => {
    if (!selectedClient || busy || request.current) return;
    const controller = new AbortController();
    request.current=controller;setBusy(true);setError("");setResult(null);
    try {
      const {data} = await client.get(PATH+"/clients/"+selectedClient.id+"/preview",{signal:controller.signal});
      const verified = validateQualificationPreview(data,status,selectedClient);
      if (mounted.current && !controller.signal.aborted) setIntent(verified);
    } catch (err) {
      if (mounted.current && !controller.signal.aborted) setError(err?.message || "Kvalificering kunne ikke gennemgås.");
    } finally {if (request.current===controller) request.current=null;if(mounted.current)setBusy(false);}
  };
  let valid = false;
  try {valid=Boolean(intent && validateQualificationPreview(intent,status,selectedClient));} catch {}
  const prepare = async event => {
    event.preventDefault();
    if (!valid || busy || request.current || !password || !consoleReady) return;
    const controller = new AbortController();
    request.current=controller;
    const body={client_id:intent.client_id,expected_source_version:intent.source.target_version,
      expected_organization_id:intent.organization_id,expected_revision:intent.revision,
      target_release_id:intent.target.target_release_id,expected_bundle_sha256:intent.target.bundle_sha256,
      confirmed:true,local_console_ready:true,password};
    setPassword("");setBusy(true);setError("");
    try {
      const {data} = await client.post(PATH,body,{signal:controller.signal});
      const prepared = verifyQualificationOrder(data,intent);
      if(mounted.current && !controller.signal.aborted)setResult(prepared);
    } catch(err) {
      if(mounted.current && !controller.signal.aborted)setError((err?.message || "Bestillingens resultat er ukendt.")+" Hent status før nyt forsøg.");
    } finally {
      body.password="";
      if(request.current===controller)request.current=null;
      if(mounted.current){setIntent(null);setConsoleReady(false);setBusy(false);await onPrepared?.();}
    }
  };
  return <Paper elevation={0} sx={{p:{xs:2,md:2.5},borderRadius:2,bgcolor:"rgba(15,23,42,0.74)",border:"1px solid rgba(148,163,184,0.30)"}}>
    <Stack spacing={1.5}>
      <Typography variant="h6" fontWeight={850}>Releasekvalificering</Typography>
      <Typography color="text.secondary">Forbered én kontrolleret fysisk recoverytest. Almindelig udrulning forbliver lukket.</Typography>
      <Stack direction={{xs:"column",sm:"row"}} gap={1}>
        <TextField select fullWidth size="small" label="Fysisk testklient" value={selectedClient?selected:""} disabled={busy||Boolean(intent)} onChange={event=>setSelected(event.target.value)}>
          <MenuItem value="">Vælg klient</MenuItem>
          {candidates.map(row=><MenuItem key={row.id} value={String(row.id)}>{[row.name,row.organization_name,row.reported_version].filter(Boolean).join(" · ")}</MenuItem>)}
        </TextField>
        <Button variant="outlined" disabled={!selectedClient||busy||Boolean(intent)} onClick={review}>Gennemgå</Button>
      </Stack>
      {!candidates.length && !result && <Typography color="text.secondary">Ingen klient er klar til en ny kvalificeringsbestilling.</Typography>}
      {error && <Alert severity="error">{error}</Alert>}
      {result && <Alert severity="info">Bestilling forberedt. Lokal armering kræves inden aktivering. Deployment-ID: {result.deployment_id}. Adgangsvindue: 30 minutter.</Alert>}
    </Stack>
    <Dialog open={Boolean(intent)} onClose={close} fullWidth maxWidth="sm">
      <Box component="form" onSubmit={prepare}>
        <DialogTitle>Forbered fysisk recoverytest</DialogTitle>
        <DialogContent>
          <Stack spacing={2} sx={{pt:1}}>
            <Alert severity="warning">Testen fremprovokerer en aktiveringsfejl, og klienten skal automatisk gendanne den nuværende release. En lokal administrator skal have fysisk adgang til klienten. En bestilling alene starter ikke testen.</Alert>
            {!valid && <Alert severity="error">Klientstatus eller releasegrundlaget er ændret. Hent status igen.</Alert>}
            <Typography fontWeight={750}>{selectedClient?.name} · {intent?.source.target_version} → {intent?.target.target_version}</Typography>
            <FormControlLabel control={<Checkbox checked={consoleReady} disabled={busy} onChange={e=>setConsoleReady(e.target.checked)}/>} label="Fysisk konsol og lokalt recoveryberedskab er klar."/>
            <TextField fullWidth type="password" autoComplete="current-password" label="Genbekræft din adgangskode" value={password} onChange={e=>setPassword(e.target.value)} disabled={busy}/>
          </Stack>
        </DialogContent>
        <DialogActions><Button disabled={busy} onClick={close}>Annullér</Button><Button type="submit" variant="contained" disabled={!valid||!consoleReady||!password||busy}>Forbered test</Button></DialogActions>
      </Box>
    </Dialog>
  </Paper>;
}
