import * as React from "react";
import { Alert, Button, Checkbox, FormControlLabel, MenuItem, Stack, TextField, Typography } from "@mui/material";
import client from "../../api/client";

const PATH = "/api/clientflow/standard-deployments/local-repair";
const SHA = /^[a-f0-9]{64}$/;
const ID = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/;
const LABELS = {
  awaiting_client: "Afventer autentificeret lokal reparationsrapport",
  awaiting_admin: "Afventer fysisk kvittering fra superadministrator",
  awaiting_local_finalize: "Afventer lokal afslutning af installationslåsen",
  finalized: "Lokal reparation afsluttet – oprindelig recoveryfejl bevaret",
};

function verify(data, id) {
  if (data?.deployment_id !== id || !Number.isSafeInteger(data.client_id) ||
      !data.source?.target_version || !data.target?.target_version ||
      !Object.hasOwn(LABELS, data.stage) ||
      (data.stage === "awaiting_client" ? data.proof_sha256 !== null : !SHA.test(data.proof_sha256 || "")) ||
      data.automatic_recovery_passed !== false || data.deployment_authorized !== false)
    throw new Error("Reparationsbevis kunne ikke verificeres.");
  return data;
}

export default function ClientFlowLocalRepairPanel({ rows, onChanged }) {
  const pending = Array.isArray(rows) ? rows : [];
  const failed = pending.filter(row => row.state === "recovery_failed" && ID.test(row.id) && ["awaiting_client","awaiting_admin","awaiting_local_finalize"].includes(row.repair_stage));
  const unresolved = pending.length - failed.length;
  const [id, setId] = React.useState("");
  const [preview, setPreview] = React.useState(null);
  const [password, setPassword] = React.useState("");
  const [reason, setReason] = React.useState("");
  const [confirmed, setConfirmed] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState("");
  const request = React.useRef(null);
  React.useEffect(() => () => request.current?.abort(), []);
  const clear = () => {setPreview(null);setPassword("");setReason("");setConfirmed(false);setError("");};
  const review = async () => {
    if (!ID.test(id) || !failed.some(row => row.id === id) || request.current) return;
    const controller = new AbortController();
    request.current = controller;clear();setBusy(true);
    try {
      const {data} = await client.get(PATH + "/" + id + "/preview", {signal:controller.signal});
      if (!controller.signal.aborted) setPreview(verify(data, id));
    } catch (err) {
      if (!controller.signal.aborted) setError(err?.message || "Recovery kunne ikke gennemgås.");
    } finally {if (request.current === controller) request.current = null;if(!controller.signal.aborted)setBusy(false);}
  };
  const submit = async event => {
    event.preventDefault();
    if (busy || request.current || !failed.some(row => row.id === id && row.repair_stage === "awaiting_admin") || preview?.deployment_id !== id || preview.stage !== "awaiting_admin"
        || !confirmed || reason.trim().length < 12 || !password) return;
    const controller = new AbortController();
    request.current = controller;setBusy(true);setError("");
    const body = {proof_sha256:preview.proof_sha256,confirmed:true,reason:reason.trim(),password};
    setPassword("");
    try {
      const {data} = await client.post(PATH + "/" + id + "/acknowledge",body,{signal:controller.signal});
      const result = verify(data, id);
      if (result.stage !== "awaiting_local_finalize" || result.proof_sha256 !== body.proof_sha256)
        throw new Error("Kvitteringen kunne ikke verificeres.");
      if (!controller.signal.aborted) {setPreview(result);setConfirmed(false);await onChanged?.();}
    } catch(err) {
      if(!controller.signal.aborted) {setPreview(null);setConfirmed(false);setError((err?.message || "Resultat ukendt.")+" Hent status før nyt forsøg.");}
    } finally {body.password="";if(request.current===controller)request.current=null;if(!controller.signal.aborted)setBusy(false);}
  };
  if (!pending.length) return null;
  return <Stack spacing={1.5} sx={{p:2,border:1,borderColor:"divider",borderRadius:2}}>
    <Typography variant="h6" fontWeight={850}>Lokal recoveryreparation</Typography>
    {unresolved > 0 && <Alert severity="warning">{unresolved} recoveryopgave(r) kræver særskilt kontrol i Control Room. Ingen reparationsautorisation er verificeret.</Alert>}
    {failed.length > 0 && <Stack direction={{xs:"column",sm:"row"}} gap={1}>
      <TextField select size="small" fullWidth label="Fejlet deployment" value={failed.some(row=>row.id===id)?id:""} disabled={busy}
        onChange={event=>{setId(event.target.value);clear();}}>
        <MenuItem value="">Vælg deployment</MenuItem>
        {failed.map(row=><MenuItem key={row.id} value={row.id}>{row.client_name || "Klient #"+row.client_id} · Fejlet opdatering til {row.target_version}</MenuItem>)}
      </TextField>
      <Button variant="outlined" disabled={busy||!failed.some(row=>row.id===id)} onClick={review}>Gennemgå</Button>
    </Stack>}
    {error && <Alert severity="error">{error}</Alert>}
    {preview && failed.some(row=>row.id===id) && <Alert severity={preview.stage === "finalized"?"success":"info"}>{LABELS[preview.stage]} · gendannet {preview.source.target_version}</Alert>}
    {preview?.stage==="awaiting_admin" && failed.some(row=>row.id===id && row.repair_stage==="awaiting_admin") && <Stack component="form" spacing={1.5} onSubmit={submit}>
      <FormControlLabel control={<Checkbox checked={confirmed} disabled={busy} onChange={event=>setConfirmed(event.target.checked)}/>}
        label="Jeg har verificeret den lokale reparation, systemtilstand og fysiske funktioner."/>
      <TextField label="Begrundelse" value={reason} onChange={event=>setReason(event.target.value)} inputProps={{maxLength:500}} disabled={busy}/>
      <TextField type="password" autoComplete="current-password" label="Genbekræft adgangskode" value={password} onChange={event=>setPassword(event.target.value)} disabled={busy}/>
      <Button type="submit" variant="contained" disabled={busy||!confirmed||reason.trim().length<12||!password}>Kvitter for lokal reparation</Button>
    </Stack>}
  </Stack>;
}
