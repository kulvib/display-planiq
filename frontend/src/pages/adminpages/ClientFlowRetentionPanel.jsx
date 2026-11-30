import * as React from "react";
import { Accordion, AccordionDetails, AccordionSummary, Alert, Button, Checkbox, FormControlLabel, MenuItem, Stack, TextField, Typography } from "@mui/material";
import ExpandMoreIcon from "@mui/icons-material/ExpandMore";
import client from "../../api/client";
import { getAuthSessionSignal, assertActiveAuthSession } from "../../api";
import { validateRetentionStatus, verifyRetentionAbandonment, verifyRetentionRemoteCommand } from "./clientflowRetention.mjs";

const PATH = "/api/clientflow/release-administration/retention/clients/";
const LABELS = {reserved:"Reserveret – endnu ikke autoriseret til udførelse", execution_fenced:"Udførelsesbarriere passeret – recovery påkrævet", abandoned:"Centralt annulleret", reconciled:"Centralt afsluttet"};

export default function ClientFlowRetentionPanel({ clients, onChanged }) {
  const [id, setId] = React.useState("");
  const [operationId, setOperationId] = React.useState("");
  const [review, setReview] = React.useState(null);
  const [checked, setChecked] = React.useState(false);
  const [password, setPassword] = React.useState("");
  const [confirmed, setConfirmed] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState("");
  const [message, setMessage] = React.useState("");
  const request = React.useRef(null);
  React.useEffect(() => {
    const auth = getAuthSessionSignal();
    const clearSecrets = () => {setPassword("");request.current?.abort();};
    auth?.addEventListener("abort", clearSecrets, {once:true});
    return () => {auth?.removeEventListener("abort", clearSecrets);request.current?.abort();};
  }, []);
  const selected = clients.find(row => String(row.id) === id);
  const clear = () => {setReview(null);setChecked(false);setPassword("");setConfirmed(false);setError("");setMessage("");};

  const run = async (fn) => {
    if (request.current) return;
    const controller = new AbortController();
    const auth = getAuthSessionSignal();
    if (auth?.aborted) return;
    const stop = () => controller.abort();
    auth?.addEventListener("abort", stop, {once:true});
    request.current = controller;
    setBusy(true);
    try {
      assertActiveAuthSession(auth);
      await fn(controller.signal);
    } catch (err) {
      if (!controller.signal.aborted) {
        setReview(null);setChecked(false);setConfirmed(false);
        setError((err?.message || "Retentionstatus ukendt.") + " Hent status igen.");
      }
    } finally {
      auth?.removeEventListener("abort", stop);
      if (request.current === controller) request.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  };
  const lookup = () => {
    if (!selected || busy || (operationId && !/^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/.test(operationId))) return;
    clear();
    void run(async signal => {
      const {data} = await client.get(PATH + selected.id, {signal, params:operationId ? {operation_id:operationId} : undefined});
      const result = validateRetentionStatus(data, selected.id, operationId || null);
      if (!signal.aborted) {setReview(result);setChecked(true);}
    });
  };
  const abandon = event => {
    event.preventDefault();
    if (!selected || busy || review?.client_id !== selected.id || review?.state !== "reserved" ||
        review.can_abandon !== true || !confirmed || !password) return;
    const reviewed = review;
    const body = {reservation_sha256: reviewed.reservation_sha256, confirmed:true, password};
    setPassword("");setError("");setMessage("");
    void run(async signal => {
      try {
        const {data} = await client.post(PATH + selected.id + "/" + reviewed.operation_id + "/abandon", body, {signal});
        verifyRetentionAbandonment(data, reviewed);
        if (!signal.aborted) {
          setReview(null);setChecked(false);setConfirmed(false);setOperationId(reviewed.operation_id);
          setMessage("Centralt annulleret. Lokal journal og installationslås er ikke verificeret afsluttet.");
          await onChanged?.();
        }
      } finally {body.password="";}
    });
  };

  const remoteRecovery = (event, authorize) => {
    event.preventDefault();
    if (!selected || busy || review?.client_id !== selected.id ||
        (authorize ? !(review.remote_recovery?.can_authorize || review.remote_recovery?.can_resume) || !confirmed || !password : !review.remote_recovery?.can_prepare)) return;
    const reviewed = review;
    const body = {reservation_sha256:reviewed.reservation_sha256, ...(authorize ? {confirmed:true,password} : {})};
    setPassword("");setError("");setMessage("");
    void run(async signal => {
      try {
        const path = PATH + selected.id + "/" + reviewed.operation_id;
        const {data} = await client.post(path + (authorize ? "/remote-authorize" : "/remote-prepare"), body, {signal});
        verifyRetentionRemoteCommand(data, reviewed);
        if (!signal.aborted) {
          setOperationId(reviewed.operation_id);setConfirmed(false);
          setMessage(authorize ? "Recovery bestilt. Klientens installation og lokale afslutning afventer bevis." : "Nøglegenerering bestilt på klienten.");
          const fresh = await client.get(PATH + selected.id, {signal,params:{operation_id:reviewed.operation_id}});
          if (!signal.aborted) setReview(validateRetentionStatus(fresh.data, selected.id, reviewed.operation_id));
        }
      } finally {if (authorize) body.password="";}
    });
  };

  // Only watch a selected, explicitly requested operation while its System
  // command is pending. No background fleet polling or automatic mutations.
  React.useEffect(() => {
    if (!selected || !review || busy || !["queued","claimed"].some(state =>
        [review.remote_recovery?.prepare_state,review.remote_recovery?.install_state].includes(state))) return undefined;
    let timer;
    const schedule = () => {
      clearTimeout(timer);
      if (document.visibilityState !== "visible") return;
      timer = setTimeout(() => {
        if (document.visibilityState !== "visible") return;
        const reviewed = review;
        void run(async signal => {
          const {data} = await client.get(PATH + selected.id, {signal,params:{operation_id:reviewed.operation_id}});
          if (!signal.aborted) setReview(validateRetentionStatus(data,selected.id,reviewed.operation_id));
        });
      },5000);
    };
    document.addEventListener("visibilitychange",schedule);
    schedule();
    return () => {clearTimeout(timer);document.removeEventListener("visibilitychange",schedule);};
  },[selected,review,busy]);

  return <Accordion disableGutters defaultExpanded={false} sx={{border:1,borderColor:"divider",borderRadius:2}}>
    <AccordionSummary expandIcon={<ExpandMoreIcon/>}><Typography fontWeight={850}>Lokal releaseoprydning · recovery</Typography></AccordionSummary>
    <AccordionDetails>
      <Stack spacing={1.5}>
        <Stack direction={{xs:"column",sm:"row"}} gap={1}>
          <TextField select size="small" fullWidth label="Klient" value={selected?id:""} disabled={busy}
            onChange={event=>{setId(event.target.value);setOperationId("");clear();}}>
            <MenuItem value="">Vælg klient</MenuItem>
            {clients.map(row=><MenuItem key={row.id} value={String(row.id)}>{row.name}</MenuItem>)}
          </TextField>
          <Button variant="outlined" disabled={busy||!selected} onClick={lookup}>Hent status</Button>
        </Stack>
        <TextField size="small" label="Operations-ID (valgfri, ved historisk recovery)" value={operationId}
          disabled={busy} onChange={event=>{setOperationId(event.target.value.trim());clear();}} inputProps={{maxLength:36}}/>
        {error && <Alert severity="error">{error}</Alert>}
        {message && <Alert severity="info">{message}</Alert>}
        {checked && selected && !review && <Typography color="text.secondary">Ingen uafsluttet central reservation. Lokal tilstand er ikke verificeret.</Typography>}
        {selected && review?.client_id === selected.id && <>
          <Alert severity={review.state==="execution_fenced"?"warning":"info"}>{LABELS[review.state]} · {review.retire_release_ids[0]}</Alert>
          {review.credential_revoked && <Alert severity="warning">Klientens credential er tilbagekaldt. Lokal afslutning kræver særskilt recovery.</Alert>}
          {review.state==="reserved" && review.can_abandon === true && <Stack component="form" spacing={1.5} onSubmit={abandon}>
            <FormControlLabel control={<Checkbox checked={confirmed} disabled={busy} onChange={event=>setConfirmed(event.target.checked)}/>} label="Annullér kun den viste reservation. Ingen sletning eller tvungen oplåsning."/>
            <TextField type="password" autoComplete="current-password" label="Genbekræft adgangskode" value={password} disabled={busy} onChange={event=>setPassword(event.target.value)} />
            <Button type="submit" variant="contained" disabled={busy||!confirmed||!password}>Annullér reservation</Button>
          </Stack>}
          {review.remote_recovery && <>
            {!review.remote_recovery.channel_available && review.can_recover_credential && <Alert severity="warning">Den uafhængige System-kanal er ikke verificeret. Automatisk recovery er spærret.</Alert>}
            {review.remote_recovery.can_prepare && <Button variant="outlined" disabled={busy} onClick={event=>remoteRecovery(event,false)}>Klargør recovery</Button>}
            {["queued","claimed"].includes(review.remote_recovery.prepare_state) && <Alert severity="info">Klienten klargør automatisk en ny nøgle.</Alert>}
            {(review.remote_recovery.can_authorize || review.remote_recovery.can_resume) && <Stack component="form" spacing={1.5} onSubmit={event=>remoteRecovery(event,true)}>
              <Alert severity="info">{review.remote_recovery.can_resume ? "Erstatningsnøgle registreret. Genoptag sikker installation." : "Ny nøgle klargjort på klienten. Ingen manuel nøgleudveksling."}</Alert>
              <FormControlLabel control={<Checkbox checked={confirmed} disabled={busy} onChange={event=>setConfirmed(event.target.checked)}/>} label="Genetablér updaterens adgang for denne klient og operation."/>
              <TextField type="password" autoComplete="current-password" label="Genbekræft adgangskode" value={password} disabled={busy} onChange={event=>setPassword(event.target.value)}/>
              <Button type="submit" variant="contained" disabled={busy||!confirmed||!password}>Godkend recovery</Button>
            </Stack>}
            {["queued","claimed"].includes(review.remote_recovery.install_state) && <Alert severity="info">Sikker recovery er i gang på klienten.</Alert>}
            {review.remote_recovery.credential_install_reported && <Alert severity="info">Klienten har rapporteret installation af erstatningscredential. Retentionens lokale afslutning er endnu ikke verificeret.</Alert>}
            {["failed","expired","cancelled"].includes(review.remote_recovery.install_state) && <Alert severity="warning">Recovery blev ikke bekræftet. Hent status før nyt forsøg.</Alert>}
          </>}
        </>}
      </Stack>
    </AccordionDetails>
  </Accordion>;
}
