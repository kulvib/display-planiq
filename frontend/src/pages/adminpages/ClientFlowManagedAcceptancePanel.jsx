import * as React from "react";
import { Alert, Button, Checkbox, Dialog, DialogActions, DialogContent, DialogTitle, FormControlLabel, MenuItem, Stack, TextField, Typography } from "@mui/material";
import client from "../../api/client";
import { releasePanelSx, releaseFieldSx } from "./clientflowReleaseSurface.mjs";

const PATH = "/api/clientflow/standard-deployments/managed/physical-acceptance";
const EMPTY = {tester:"", physical:false, recovery:false, pilot:"", recoveryRef:"", recoveryDeployment:"", password:""};

export default function ClientFlowManagedAcceptancePanel({status,onAccepted}) {
  const policy = status.managed_rollout;
  const candidates = status.available_clients.filter(row => row.reported_version === policy.target_version);
  const [selected,setSelected] = React.useState("");
  const [preview,setPreview] = React.useState(null);
  const [form,setForm] = React.useState(EMPTY);
  const [busy,setBusy] = React.useState(false);
  const [message,setMessage] = React.useState("");
  const [error,setError] = React.useState("");
  const request = React.useRef(null);
  React.useEffect(() => () => request.current?.abort(), []);
  const clientId = candidates.some(row => String(row.id) === selected) ? Number(selected) : null;
  const update = (key,value) => setForm(previous => ({...previous,[key]:value}));
  const close = () => {if (!busy) {setPreview(null);setForm(EMPTY);}};
  const review = async () => {
    if (busy || request.current || !clientId) return;
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);setError("");setMessage("");
    try {
      const {data} = await client.get(PATH + "/clients/" + clientId + "/preview", {signal:controller.signal});
      if (controller.signal.aborted) return;
      if (data?.available !== true) {
        setMessage(data?.decision === "accepted" && data.acceptance_id ? "Fysisk accept er allerede registreret." : data?.reason || "Fysisk accept kan ikke registreres nu.");
        return;
      }
      if (data.client_id !== clientId || data.target_release_id !== policy.target_release_id ||
          data.target_version !== policy.target_version || data.revision !== status.revision ||
          !/^[a-f0-9]{64}$/.test(data.bundle_sha256 || "") ||
          !Array.isArray(data.recovery_proofs) || !data.recovery_proofs.length || data.recovery_proofs.length > 100 ||
          data.recovery_proofs.some(row => row.client_id !== clientId ||
            typeof row.deployment_id !== "string" || !/^[a-f0-9-]{36}$/.test(row.deployment_id) ||
            !["incoming_failed_update","outgoing_qualification_restore"].includes(row.kind) ||
            (row.kind==="incoming_failed_update" ?
              row.failed_release_id!==data.target_release_id || row.failed_bundle_sha256!==data.bundle_sha256 :
              row.restored_release_id!==data.target_release_id || row.restored_bundle_sha256!==data.bundle_sha256)) ||
          new Set(data.recovery_proofs.map(row=>row.deployment_id)).size !== data.recovery_proofs.length ||
          !Array.isArray(data.testers) || !data.testers.length || data.testers.length > 100 ||
          data.testers.some(row => !Number.isSafeInteger(row.id) || row.id <= 0 || typeof row.name !== "string" ||
            !["self","independent"].includes(row.approval_mode)) ||
          data.testers.filter(row=>row.approval_mode==="self").length !== 1 ||
          new Set(data.testers.map(row=>row.id)).size !== data.testers.length)
        throw new Error("Acceptgrundlaget er ændret.");
      setForm({...EMPTY,tester:data.testers.length===1 ? String(data.testers[0].id) : "",recoveryDeployment:data.recovery_proofs.length===1 ? data.recovery_proofs[0].deployment_id : ""});setPreview(data);
    } catch (err) {
      if (!controller.signal.aborted) setError(err?.message || "Acceptgrundlaget kunne ikke hentes.");
    } finally {if (request.current === controller) request.current = null;if (!controller.signal.aborted) setBusy(false);}
  };
  const stillValid = preview && clientId === preview.client_id && policy.review_available === false &&
    status.revision === preview.revision && policy.target_release_id === preview.target_release_id &&
    status.closed_standard_transition_pending !== true;
  const referenceValid = value => /^[A-Za-z0-9][A-Za-z0-9._:/-]{11,159}$/.test(value);
  const selectedTester = preview?.testers.find(row=>String(row.id)===form.tester);
  const valid = stillValid && form.physical && form.recovery && form.password &&
    referenceValid(form.pilot) && referenceValid(form.recoveryRef) && form.pilot !== form.recoveryRef &&
    Boolean(selectedTester) && preview.recovery_proofs.some(row=>row.deployment_id===form.recoveryDeployment);
  const submit = async event => {
    event.preventDefault();
    if (!valid || busy || request.current) return;
    const controller = new AbortController();
    request.current = controller;
    const body = {client_id:preview.client_id,tested_by_user_id:Number(form.tester),
      approval_mode:selectedTester.approval_mode,
      expected_revision:preview.revision,target_release_id:preview.target_release_id,
      expected_bundle_sha256:preview.bundle_sha256,physical_verified:form.physical,recovery_verified:form.recovery,
      pilot_reference:form.pilot,recovery_reference:form.recoveryRef,recovery_deployment_id:form.recoveryDeployment,password:form.password};
    update("password","");setBusy(true);setError("");
    try {
      const {data} = await client.post(PATH,body,{signal:controller.signal});
      if (controller.signal.aborted) return;
      if (!data?.acceptance_id || data.client_id !== body.client_id || data.release_id !== body.target_release_id ||
          data.approval_mode !== body.approval_mode || data.independent_review !== (body.approval_mode==="independent") ||
          data.deployment_authorized !== false || data.promotion_applied !== false)
        throw new Error("Backendresultatet kunne ikke verificeres.");
      setMessage("Fysisk accept registreret. Standardpromovering kræver fortsat særskilt driftsreview.");
    } catch (err) {
      if (!controller.signal.aborted) setError((err?.message || "Accept kunne ikke registreres.") + " Hent status før et nyt forsøg.");
    } finally {
      body.password = "";
      if (request.current === controller) request.current = null;
      if (!controller.signal.aborted) {setPreview(null);setForm(EMPTY);setBusy(false);await onAccepted?.();}
    }
  };
  if (!candidates.length) return null;
  return <Stack component="section" aria-label="Fysisk releaseaccept" spacing={1.5} sx={releasePanelSx}>
    <Typography variant="h6" fontWeight={850}>Fysisk releaseaccept</Typography>
    <Typography color="text.secondary">Registrér kun en faktisk gennemført fysisk test og dokumenteret recovery. Du kan godkende din egen test eller gennemgå en anden superadministrators test. Dette bestiller ikke en opdatering.</Typography>
    <Stack direction={{xs:"column",sm:"row"}} gap={1}>
      <TextField select size="small" fullWidth label="Klient" value={clientId ? selected : ""} onChange={event=>setSelected(event.target.value)} disabled={busy || Boolean(preview)}>
        <MenuItem value="">Vælg klient</MenuItem>
        {candidates.map(row=><MenuItem key={row.id} value={String(row.id)}>{row.name} · {row.reported_version}</MenuItem>)}
      </TextField>
      <Button variant="outlined" disabled={!clientId || busy || Boolean(preview)} onClick={()=>void review()}>Gennemgå accept</Button>
    </Stack>
    {message && <Alert severity="info">{message}</Alert>}
    {error && <Alert severity="error">{error}</Alert>}
    <Dialog open={Boolean(preview)} onClose={close} maxWidth="sm" fullWidth sx={releaseFieldSx}>
      <form onSubmit={submit}>
        <DialogTitle>Registrér fysisk accept · {preview?.target_version}</DialogTitle>
        <DialogContent>
          <Stack spacing={2} sx={{pt:1}}>
            <Alert severity="warning">Bekræftelse er en menneskelig attestation. Systemet verificerer installeret release og det autentificerede recoveryforløb. Den fysiske test skal stadig bekræftes af dig.</Alert>
            {!stillValid && <Alert severity="error">Releasegrundlaget er ændret. Luk dialogen og hent status igen.</Alert>}
            <TextField select label="Ansvarlig tester" value={form.tester} disabled={busy} onChange={e=>update("tester",e.target.value)}>
              <MenuItem value="">Vælg ansvarlig tester</MenuItem>
              {(preview?.testers || []).map(row=><MenuItem key={row.id} value={String(row.id)}>{row.name}{row.approval_mode==="self" ? " (egen godkendelse)" : " (uafhængig godkendelse)"}</MenuItem>)}
            </TextField>
            {selectedTester?.approval_mode==="self" && <Alert severity="info">Egen godkendelse registreres med din brugeridentitet og uden uafhængig persongodkendelse. Kravene til fysisk test og recovery er uændrede.</Alert>}
            <TextField label="Reference til fysisk test" value={form.pilot} disabled={busy} onChange={e=>update("pilot",e.target.value)} inputProps={{maxLength:160}} />
            <TextField select label="Verificeret recovery" value={form.recoveryDeployment} disabled={busy} onChange={e=>update("recoveryDeployment",e.target.value)}>
              <MenuItem value="">Vælg recoveryforløb</MenuItem>
              {(preview?.recovery_proofs || []).map(row=><MenuItem key={row.deployment_id} value={row.deployment_id}>{row.kind==="outgoing_qualification_restore" ? "Gendannelse af den aktuelle release" : "Rollback ved fejlet opdatering"} · {row.deployment_id.slice(0,8)}</MenuItem>)}
            </TextField>
            <TextField label="Reference til recoverytest" value={form.recoveryRef} disabled={busy} onChange={e=>update("recoveryRef",e.target.value)} inputProps={{maxLength:160}} />
            <FormControlLabel control={<Checkbox checked={form.physical} disabled={busy} onChange={e=>update("physical",e.target.checked)} />} label="Jeg har gennemgået den gennemførte fysiske test." />
            <FormControlLabel control={<Checkbox checked={form.recovery} disabled={busy} onChange={e=>update("recovery",e.target.checked)} />} label="Jeg har gennemgået det gennemførte recoveryforløb." />
            <TextField label="Din adgangskode" type="password" autoComplete="current-password" value={form.password} disabled={busy} onChange={e=>update("password",e.target.value)} />
          </Stack>
        </DialogContent>
        <DialogActions><Button onClick={close} disabled={busy}>Annullér</Button><Button type="submit" variant="contained" disabled={!valid || busy}>Registrér accept</Button></DialogActions>
      </form>
    </Dialog>
  </Stack>;
}
