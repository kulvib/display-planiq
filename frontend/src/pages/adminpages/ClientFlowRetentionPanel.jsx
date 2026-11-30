import * as React from "react";
import { Accordion, AccordionDetails, AccordionSummary, Alert, Button, Checkbox, FormControlLabel, MenuItem, Stack, TextField, Typography } from "@mui/material";
import ExpandMoreIcon from "@mui/icons-material/ExpandMore";
import client from "../../api/client";
import { getAuthSessionSignal, assertActiveAuthSession } from "../../api";
import { validateRetentionStatus, verifyRetentionAbandonment, verifyRetentionRecoveryCode } from "./clientflowRetention.mjs";

const PATH = "/api/clientflow/release-administration/retention/clients/";
const LABELS = {reserved:"Reserveret – endnu ikke autoriseret til udførelse", execution_fenced:"Udførelsesbarriere passeret – recovery påkrævet", abandoned:"Centralt annulleret", reconciled:"Centralt afsluttet"};

export default function ClientFlowRetentionPanel({ clients, onChanged }) {
  const [id, setId] = React.useState("");
  const [operationId, setOperationId] = React.useState("");
  const [keyId, setKeyId] = React.useState("");
  const [recoveryCode, setRecoveryCode] = React.useState(null);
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
    const clearSecrets = () => {setRecoveryCode(null);setPassword("");request.current?.abort();};
    auth?.addEventListener("abort", clearSecrets, {once:true});
    return () => {auth?.removeEventListener("abort", clearSecrets);request.current?.abort();};
  }, []);
  const selected = clients.find(row => String(row.id) === id);
  const clear = () => {setReview(null);setChecked(false);setPassword("");setConfirmed(false);setError("");setMessage("");setKeyId("");setRecoveryCode(null);};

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

  const authorizeRecovery = event => {
    event.preventDefault();
    if (!selected || busy || review?.client_id !== selected.id || review.can_recover_credential !== true ||
        !/^[a-f0-9]{32}$/.test(keyId) || !confirmed || !password) return;
    const reviewed = review;
    const body = {reservation_sha256:reviewed.reservation_sha256, expected_key_id:keyId, confirmed:true, password};
    setPassword("");setError("");setMessage("");setRecoveryCode(null);
    void run(async signal => {
      try {
        const {data} = await client.post(PATH + selected.id + "/" + reviewed.operation_id + "/recover-credential", body, {signal});
        const verified = verifyRetentionRecoveryCode(data, reviewed, body.expected_key_id);
        if (!signal.aborted) {setRecoveryCode(verified);setConfirmed(false);}
      } finally {body.password="";}
    });
  };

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
          {review.can_recover_credential === true && !recoveryCode && <Stack component="form" spacing={1.5} onSubmit={authorizeRecovery}>
            <TextField label="Ny nøgles verificerede fingerprint" value={keyId} disabled={busy}
              onChange={event=>setKeyId(event.target.value.trim().toLowerCase())} inputProps={{maxLength:32}}/>
            <FormControlLabel control={<Checkbox checked={confirmed} disabled={busy} onChange={event=>setConfirmed(event.target.checked)}/>}
              label="Jeg har verificeret den lokale klient og den nye nøgles fingerprint." />
            <TextField type="password" autoComplete="current-password" label="Genbekræft adgangskode" value={password} disabled={busy} onChange={event=>setPassword(event.target.value)}/>
            <Button type="submit" variant="contained" disabled={busy||!confirmed||!password||!/^[a-f0-9]{32}$/.test(keyId)}>Autoriser credential-recovery</Button>
          </Stack>}
          {recoveryCode && <Alert severity="warning">
            <Stack spacing={1}>
              <Typography>Engangskode til den verificerede nye nøgle. Overfør kun via en betroet kanal til klientens lokale administrator.</Typography>
              <TextField label="Recoverykode" value={recoveryCode.code} InputProps={{readOnly:true}} autoComplete="off"/>
              <Typography variant="caption">Udløber: {recoveryCode.expires_at} (servertid UTC)</Typography>
              <Button onClick={()=>setRecoveryCode(null)}>Skjul kode</Button>
            </Stack>
          </Alert>}
        </>}
      </Stack>
    </AccordionDetails>
  </Accordion>;
}
