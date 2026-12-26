import * as React from "react";
import { Accordion, AccordionDetails, AccordionSummary, Alert, Box, Button, Checkbox, Chip, Dialog, DialogActions, DialogContent, DialogTitle, LinearProgress, MenuItem, Paper, Stack, TextField, Typography } from "@mui/material";
import client from "../../api/client";
import { releasePanelSx, releaseColors, releaseFieldSx } from "./clientflowReleaseSurface.mjs";
import { getAuthSessionSignal } from "../../api";
import { BASELINE_ID, BASELINE_VERSION, MAX_ORDER_CLIENTS, eligibleOrderClients, prepareOrderTargets, validateOrderAvailability, verifyOrderResult, orderClientReadiness, requireUnchangedOrderDestination, receiptStorageKey, pendingOrderLocator, readPendingOrder, rememberPendingOrder, clearPendingOrder, updateBlockerMessage } from "./clientflowStandardOrders.mjs";

import { organizationOptions, organizationScope, filterRolloutClients, reconcileVisibleSelection, bindOrganizationTargets } from "./clientflowRolloutSelection.mjs";

const ORDER_PATH = "/api/clientflow/standard-deployments";
const READINESS = {
  inventory_unverified: ["Status ufuldstændig", "warning"],
  active_operation: ["Aktiv opdatering", "info"],
  unknown_source: ["Kildeversion ukendt", "warning"],
  target_reported: ["Målversion rapporteret", "default"],
  source_not_certified: ["Ingen dokumenteret direkte overgang", "warning"],
  authority_closed: ["Opdatering ikke frigivet", "default"],
  reviewable: ["Kan gennemgås", "info"],
};

export default function ClientFlowStandardOrderPanel({status, onAuthorized, managed = false, statusAvailable = true}) {
  const policy = managed ? status.managed_rollout : null;
  const max = policy?.max_clients ?? MAX_ORDER_CLIENTS;
  const targetVersion = policy?.target_version ?? BASELINE_VERSION;
  const targetId = policy?.target_release_id ?? BASELINE_ID;
  const orderPath = ORDER_PATH + (managed ? "/managed" : "");
  const selectionHeadingId = React.useId();
  const [query, setQuery] = React.useState("");
  const [organization, setOrganization] = React.useState("all");
  const [selected, setSelected] = React.useState([]);
  const [intent, setIntent] = React.useState(null);
  const [password, setPassword] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [operation, setOperation] = React.useState(null);
  const [error, setError] = React.useState("");
  const [message, setMessage] = React.useState("");
  const actorId = status.receipt_actor_id;
  const [receiptState,setReceiptState] = React.useState({ready:false,locator:null});
  const [receiptRetry,setReceiptRetry] = React.useState(0);
  const [acknowledgeUnknown,setAcknowledgeUnknown] = React.useState(null);
  const request = React.useRef(null);
  const mounted = React.useRef(false);
  React.useEffect(() => {
    mounted.current = true;
    const auth = getAuthSessionSignal();
    const stop = () => { request.current?.abort(); setPassword(""); setIntent(null); };
    auth?.addEventListener("abort", stop, {once:true});
    return () => { mounted.current = false; auth?.removeEventListener("abort",stop); request.current?.abort(); };
  }, []);
  React.useEffect(() => {
    if (!managed) return undefined;
    const controller = new AbortController();
    const auth = getAuthSessionSignal();
    if (auth?.aborted) return undefined;
    const stop = () => controller.abort();
    auth?.addEventListener("abort",stop,{once:true});
    const sync = async () => {
      if (request.current || controller.signal.aborted) return;
      let locator;
      try {
        locator = readPendingOrder(window.localStorage,actorId);
        setReceiptState({ready:true,locator});
      } catch {
        setReceiptState({ready:false,locator:null});
        return;
      }
      if (!locator || !statusAvailable) return;
      try {
        const {data} = await client.get(orderPath+"/receipts/"+locator.request_id,{signal:controller.signal});
        verifyOrderResult(data,locator.targets,locator.target_release_id,locator.request_id);
        if (controller.signal.aborted || request.current) return;
        clearPendingOrder(window.localStorage,actorId,locator.request_id);
        setReceiptState({ready:true,locator:readPendingOrder(window.localStorage,actorId)});
        setAcknowledgeUnknown(null);
        setError("");
        setMessage(locator.targets.length+" opdatering(er) bestilt. Tidligere kvittering genfundet. Reference: "+locator.request_id+". Følg aktiv status eller seneste afsluttede resultat nedenfor.");
      } catch {
        // Absence or a failed lookup is not evidence that the order failed.
      }
    };
    const retry = event => {
      if (event.type==="storage" && event.key!==null) {
        try { if (event.key!==receiptStorageKey(actorId)) return; } catch { return; }
      }
      setReceiptRetry(n=>n+1);
    };
    void sync();
    window.addEventListener("online",retry);
    window.addEventListener("storage",retry);
    return () => {
      controller.abort();
      auth?.removeEventListener("abort",stop);
      window.removeEventListener("online",retry);
      window.removeEventListener("storage",retry);
    };
  },[managed,actorId,status,statusAvailable,orderPath,receiptRetry,busy]);
  const eligible = React.useMemo(() => eligibleOrderClients(status, managed), [status, managed]);
  const organizations = React.useMemo(() => organizationOptions(status.available_clients || []), [status.available_clients]);
  const filtered = React.useMemo(() => filterRolloutClients(eligible, organization, query), [eligible, organization, query]);
  const readiness = React.useMemo(() => orderClientReadiness(status, managed), [status, managed]);
  const shown = React.useMemo(() => filterRolloutClients(readiness, organization, query), [readiness, organization, query]);
  const ids = React.useMemo(() => new Set(filtered.map(row=>row.id)), [filtered]);
  const visible = reconcileVisibleSelection(selected, filtered, max);
  React.useEffect(() => {
    setSelected(previous => reconcileVisibleSelection(previous, filtered, max));
  }, [filtered, max]);
  const selectOrganization = value => {setOrganization(value);setSelected([]);setError("");};
  const selectQuery = value => {setQuery(value);setSelected([]);setError("");};
  const allowed = (managed ? policy?.review_available === true && statusAvailable &&
    receiptState.ready && !receiptState.locator : status.standard_order_review_available === true) &&
    status.active_deployments_complete === true;
  // Recheck the exact review against the current live snapshot, not merely
  // the original revision. A reduced cap, changed source, or closed scope
  // invalidates a pending review without resubmitting any request.
  const currentReviewedTargets = () => {
    if (!intent || !allowed) throw new Error("Releasekontrollen er ændret");
    validateOrderAvailability(intent.authority, policy);
    requireUnchangedOrderDestination(intent.authority, targetId, targetVersion, status.revision);
    const targets = bindOrganizationTargets(prepareOrderTargets(status, visible, managed), filtered, organization);
    if (intent.scopeKey !== organization || JSON.stringify(targets)!==JSON.stringify(intent.targets))
      throw new Error("Klientvalget, organisationen eller releasekontrollen er ændret");
    return targets;
  };
  let reviewInvalid = false;
  if (intent && !busy) {
    try { currentReviewedTargets(); }
    catch { reviewInvalid = true; }
  }
  React.useEffect(() => {
    if (!reviewInvalid || busy) return;
    setIntent(null);setPassword("");setSelected([]);
    setError("Releasekontrollen eller klientvalget er ændret – gennemgå bestillingen igen.");
  }, [reviewInvalid, busy]);
  const toggle = (id) => setSelected((previous) => previous.includes(id) ? previous.filter((value) => value !== id) :
    previous.length < max && ids.has(id) ? [...previous,id] : previous);
  const close = () => { if (!busy) {setIntent(null);setPassword("");} };
  const review = async () => {
    if (busy || request.current || !allowed || getAuthSessionSignal()?.aborted) return;
    let targets;
    try { targets = bindOrganizationTargets(prepareOrderTargets(status, visible, managed), filtered, organization); }
    catch (err) {setError(err.message);return;}
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);setOperation("review");setError("");setMessage("");
    try {
      const {data} = await client.get(orderPath + "/availability", {signal:controller.signal});
      const authority = validateOrderAvailability(data, policy);
      if (!mounted.current || controller.signal.aborted) return;
      if (authority.revision !== status.revision) throw new Error("Releasekontrollen er ændret – hent status igen");
      setIntent({authority, targets, scope:organizationScope(organization), scopeKey:organization,
        names:targets.map(target=>{
          const row = filtered.find(value=>value.id===target.client_id);
          return [row?.name || "#"+target.client_id, row?.organization_name || "Ingen organisation"].join(" · ");
        })});
    } catch (err) {
      if (mounted.current && !controller.signal.aborted) setError(err?.message || "Kunne ikke kontrollere releaseautorisation");
    } finally {
      if (request.current === controller) request.current = null;
      if (mounted.current) {setBusy(false);setOperation(null);}
    }
  };
  const confirm = async (event) => {
    event.preventDefault();
    if (busy || request.current || !intent || !password || !allowed || getAuthSessionSignal()?.aborted) return;
    let targets;
    try {
      targets = currentReviewedTargets();
    } catch (err) {setError(err.message);setIntent(null);setPassword("");return;}
    let requestId = null;
    if (managed) {
      try {
        requestId = globalThis.crypto.randomUUID();
        const locator = rememberPendingOrder(window.localStorage,actorId,pendingOrderLocator(requestId,targetId,targets));
        setReceiptState({ready:true,locator});
        setAcknowledgeUnknown(null);
      } catch {
        setError("Sikker bestillingsreference kunne ikke gemmes. Ingen bestilling sendt.");
        setPassword("");setIntent(null);setReceiptRetry(n=>n+1);return;
      }
    }
    const controller = new AbortController();
    request.current = controller;
    const body = {target_release_id:targetId, expected_bundle_sha256:intent.authority.bundle_sha256,
      expected_revision:intent.authority.revision, organization_scope:intent.scope, targets, confirmed:true, password,
      ...(requestId ? {request_id:requestId} : {}),
      ...(managed && requestId && intent.authority.offline_queue_hours === 24 ? {queue_offline:true} : {})};
    setPassword("");setBusy(true);setOperation("submit");setError("");
    try {
      const {data} = await client.post(orderPath, body, {signal:controller.signal});
      verifyOrderResult(data, targets, targetId, requestId);
      if (!mounted.current || controller.signal.aborted) return;
      if (requestId) {
        clearPendingOrder(window.localStorage,actorId,requestId);
        setReceiptState({ready:true,locator:readPendingOrder(window.localStorage,actorId)});
      }
      setSelected([]);setMessage(targets.length + " opdatering(er) bestilt. Følg aktiv status eller seneste afsluttede resultat nedenfor." + (requestId ? " Reference: " + requestId : ""));
    } catch (err) {
      // A transport failure can occur after commit. Reconcile by a read-only
      // receipt lookup; never issue a second POST automatically.
      if (requestId && mounted.current && !controller.signal.aborted) {
        setOperation("receipt");
        try {
          const {data} = await client.get(orderPath + "/receipts/" + requestId, {signal:controller.signal});
          verifyOrderResult(data, targets, targetId, requestId);
          if (!mounted.current || controller.signal.aborted) return;
          clearPendingOrder(window.localStorage,actorId,requestId);
          setReceiptState({ready:true,locator:readPendingOrder(window.localStorage,actorId)});
          setSelected([]);
          setMessage(targets.length + " opdatering(er) bestilt. Kvittering genfundet. Reference: " + requestId + ". Følg aktiv status eller seneste afsluttede resultat nedenfor.");
        } catch {
          if (mounted.current && !controller.signal.aborted) {
            setSelected([]);
            setError("Bestillingen kunne ikke bekræftes. Gentag ikke bestillingen uden at kontrollere status. Reference: " + requestId);
          }
        }
      } else if (mounted.current && !controller.signal.aborted) {
        setError((err?.message || "Bestillingens resultat er ukendt") + " Hent status før et nyt forsøg.");
      }
    } finally {
      body.password = "";
      if (request.current === controller) request.current = null;
      if (mounted.current) {
        setIntent(null);setBusy(false);setOperation(null);
        // A request interrupted after commit is not safe to retry blindly.
        await onAuthorized?.();
      }
    }
  };
  return <Paper component="section" aria-label="Opdatering" elevation={0} sx={releasePanelSx}>
    <Stack spacing={2}>
      <Box sx={{display:"flex",alignItems:"center",justifyContent:"space-between",flexWrap:"wrap",columnGap:2,rowGap:1}}>
        <Typography variant="h6" fontWeight={850}>{managed ? "Opdatering" : "Installer standardrelease"}</Typography>
      </Box>
      <Typography variant="body2" color="text.secondary">Installér en nyere godkendt release på de valgte klienter.</Typography>
      {managed && !receiptState.ready && <Alert severity="warning">Bestillingsreferencen kan ikke verificeres i browseren. Nye bestillinger er spærret.</Alert>}
      {managed && receiptState.locator && <Alert severity="warning">
        <Stack spacing={1}>
          <Typography variant="body2">En tidligere bestilling afventer kvittering. Der sendes ingen ny bestilling automatisk. Reference: {receiptState.locator.request_id}</Typography>
          <Button size="small" disabled={busy || !statusAvailable} onClick={()=>setReceiptRetry(n=>n+1)}>Kontrollér kvittering igen</Button>
          <Box component="label" sx={{display:"flex",alignItems:"center",gap:1}}>
            <Checkbox checked={acknowledgeUnknown===receiptState.locator.request_id} disabled={busy || !statusAvailable}
              onChange={event=>setAcknowledgeUnknown(event.target.checked?receiptState.locator.request_id:null)} />
            <Typography variant="caption">Jeg har kontrolleret aktive opdateringer og historik og forstår, at en manglende kvittering ikke beviser, at bestillingen mislykkedes.</Typography>
          </Box>
          <Button size="small" disabled={busy || !statusAvailable || acknowledgeUnknown!==receiptState.locator.request_id} onClick={()=>{
            try {
              if(acknowledgeUnknown!==receiptState.locator.request_id ||
                !clearPendingOrder(window.localStorage,actorId,receiptState.locator.request_id))
                  throw new Error("Bestillingsreference ændret");
              setReceiptState({ready:true,locator:readPendingOrder(window.localStorage,actorId)});
              setAcknowledgeUnknown(null);setSelected([]);
              setError("Lokal afstemning afsluttet manuelt. Ingen serveroperation er annulleret eller gentaget.");
              void onAuthorized?.();
            } catch {setError("Lokal afstemning kunne ikke afsluttes");}
          }}>Afslut kun lokal afstemning</Button>
        </Stack>
      </Alert>}
      {!allowed && !receiptState.locator && !busy && <Alert severity="info">{status.active_deployments_complete !== true ? "Opdateringsstatus er ufuldstændig. Ingen bestilling kan oprettes." : managed && !statusAvailable ? "Afventer verificeret live-status. Ingen ny bestilling kan oprettes." : !receiptState.ready && managed ? "Bestillingsstatus kunne ikke verificeres." : managed ? updateBlockerMessage(policy, status.stable_release_id) : "Opdatering er ikke frigivet i øjeblikket."}</Alert>}
      {busy && operation === "review" && <Alert severity="info" role="status" aria-live="polite">
        <Stack spacing={1}><Typography>Kontrollerer opdatering og releasefiler …</Typography><LinearProgress aria-label="Kontrollerer opdatering" /></Stack>
      </Alert>}
      <Accordion disableGutters defaultExpanded={!managed || allowed} variant="outlined" sx={{borderRadius:1}}>
        <AccordionSummary id={selectionHeadingId} aria-controls={selectionHeadingId+"-panel"} aria-label={"Vælg klienter"+(visible.length ? " ("+visible.length+")" : "")} expandIcon={<span aria-hidden="true">⌄</span>}><Typography fontWeight={750}>Vælg klienter{visible.length ? " (" + visible.length + ")" : ""}</Typography></AccordionSummary>
        <AccordionDetails><Stack spacing={1.5}>
      <TextField size="small" fullWidth label="Målversion" value={`ClientFlow ${targetVersion}`}
        slotProps={{input:{readOnly:true}}}
        helperText={allowed ? "Frigivet målversion" : "Registreret mål – kan ikke bestilles"} />
      <Stack spacing={1.5}>
        <TextField select size="small" label="Organisation" value={organization} disabled={busy || Boolean(intent)} onChange={(event)=>selectOrganization(event.target.value)} fullWidth>
          <MenuItem value="all">Alle organisationer</MenuItem>
          {organizations.map(([key,name])=><MenuItem key={key} value={key}>{name}</MenuItem>)}
        </TextField>
        <TextField fullWidth size="small" label="Søg klient" value={query} disabled={busy || Boolean(intent)} onChange={(event)=>selectQuery(event.target.value)} />
      </Stack>
      <Stack direction="row" gap={1} alignItems="center" flexWrap="wrap">
        <Chip label={visible.length + " / " + max + " valgt"} />
        <Button size="small" disabled={!allowed || busy || Boolean(intent) || visible.length>=max || !filtered.length}
          onClick={()=>setSelected([...new Set([...visible,...filtered.map(row=>row.id)])].slice(0,max))}>{filtered.length > max ? "Vælg op til "+max : "Vælg alle viste klienter"}</Button>
        <Button size="small" disabled={busy || Boolean(intent) || !visible.length} onClick={()=>setSelected([])}>Ryd valg</Button>
      </Stack>
      <Box sx={{maxHeight:340,overflowY:"auto",border:1,borderColor:releaseColors.panelBorder,borderRadius:2,bgcolor:releaseColors.field}}>
        {shown.map((row)=><Box key={row.id} component="label" sx={{display:"flex",alignItems:"center",gap:1,p:1,borderBottom:1,borderColor:"divider",flexWrap:"wrap"}}>
          <Checkbox checked={visible.includes(row.id)} disabled={!allowed || busy || Boolean(intent) || !ids.has(row.id) || (!visible.includes(row.id) && visible.length>=max)}
            onChange={()=>toggle(row.id)} inputProps={{"aria-label":"Vælg " + row.name}}/>
          <Box sx={{minWidth:0,flex:"1 1 180px"}}><Typography fontWeight={750}>{row.name}</Typography>
            <Typography variant="caption" color="text.secondary">{[row.organization_name,row.locality,row.reported_version ? "v"+row.reported_version : "Ukendt version"].filter(Boolean).join(" · ")}</Typography></Box>
          <Chip size="small" variant="outlined" label={READINESS[row.readiness][0]} color={READINESS[row.readiness][1]} />
        </Box>)}
        {!shown.length && <Typography sx={{p:2}} color="text.secondary">Ingen klienter matcher organisationen og søgningen.</Typography>}
      </Box>
      <Typography variant="caption" color="text.secondary">{filtered.length} af {shown.length} viste kan gennemgås. Maks. {max} pr. bestilling.</Typography>
      <Button variant="contained" disabled={!allowed || busy || Boolean(intent) || !visible.length} onClick={review}>{operation === "review" ? "Kontrollerer opdatering …" : "Gennemgå opdatering"}</Button>
        </Stack></AccordionDetails>
      </Accordion>
      {error && <Alert severity="error">{error}</Alert>}
      {message && <Alert severity="success" role="status" aria-live="polite">{message}</Alert>}
    </Stack>
    <Dialog open={Boolean(intent)} onClose={close} fullWidth maxWidth="sm" sx={releaseFieldSx}>
      <Box component="form" onSubmit={confirm}>
        <DialogTitle>Bekræft ClientFlow-opdatering</DialogTitle>
        <DialogContent>
          <Alert severity="warning" sx={{mb:2}}>Kioskbrowseren kan blive lukket, og klienterne genstarter under opdateringen.</Alert>
          {managed && intent?.authority.offline_queue_hours === 24 && <Typography variant="body2" sx={{mb:1}}>Offlineklienter venter i kø i op til 24 timer. Ved genforbindelse kontrolleres version og organisation igen, før opdateringen kan starte.</Typography>}
          <Typography fontWeight={750}>{intent?.targets.length || 0} klienter → {targetVersion}</Typography>
          <Typography sx={{mb:2}} color="text.secondary">{intent?.names.join(", ")}</Typography>
          {busy && <Alert severity="info" role="status" aria-live="polite" sx={{mb:2}}><Stack spacing={1}>
            <Typography>{operation === "receipt" ? "Kontrollerer bestillingskvittering …" : "Sender og verificerer bestilling …"}</Typography>
            <Typography variant="caption">Bestil ikke igen. Serveren kontrollerer bestillingen.</Typography>
            <LinearProgress aria-label="Behandler bestilling" />
          </Stack></Alert>}
          <TextField autoFocus fullWidth type="password" autoComplete="current-password" label="Genbekræft din adgangskode" value={password}
            onChange={(event)=>setPassword(event.target.value)} disabled={busy} />
        </DialogContent>
        <DialogActions><Button disabled={busy} onClick={close}>Tilbage</Button>
          <Button type="submit" variant="contained" disabled={!allowed || !password || busy || reviewInvalid}>{busy ? operation === "receipt" ? "Kontrollerer kvittering …" : "Bestiller opdatering …" : "Bestil opdatering"}</Button></DialogActions>
      </Box>
    </Dialog>
  </Paper>;
}
