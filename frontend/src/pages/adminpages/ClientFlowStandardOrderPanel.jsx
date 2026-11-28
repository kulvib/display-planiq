import * as React from "react";
import { Alert, Box, Button, Checkbox, Chip, Dialog, DialogActions, DialogContent, DialogTitle, MenuItem, Paper, Stack, TextField, Typography } from "@mui/material";
import client from "../../api/client";
import { BASELINE_ID, BASELINE_VERSION, MAX_ORDER_CLIENTS, eligibleOrderClients, prepareOrderTargets, validateOrderAvailability, verifyOrderResult } from "./clientflowStandardOrders.mjs";

import { organizationOptions, organizationScope, filterRolloutClients, visibleSelection, bindOrganizationTargets } from "./clientflowRolloutSelection.mjs";

const ORDER_PATH = "/api/clientflow/standard-deployments";

export default function ClientFlowStandardOrderPanel({status, onAuthorized, managed = false}) {
  const policy = managed ? status.managed_rollout : null;
  const max = policy?.max_clients ?? MAX_ORDER_CLIENTS;
  const targetVersion = policy?.target_version ?? BASELINE_VERSION;
  const targetId = policy?.target_release_id ?? BASELINE_ID;
  const orderPath = ORDER_PATH + (managed ? "/managed" : "");
  const [query, setQuery] = React.useState("");
  const [organization, setOrganization] = React.useState("all");
  const [selected, setSelected] = React.useState([]);
  const [intent, setIntent] = React.useState(null);
  const [password, setPassword] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState("");
  const [message, setMessage] = React.useState("");
  const request = React.useRef(null);
  const mounted = React.useRef(false);
  React.useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; request.current?.abort(); };
  }, []);
  const eligible = React.useMemo(() => eligibleOrderClients(status, managed), [status, managed]);
  const organizations = React.useMemo(() => organizationOptions(status.available_clients || []), [status.available_clients]);
  const filtered = React.useMemo(() => filterRolloutClients(eligible, organization, query), [eligible, organization, query]);
  const ids = React.useMemo(() => new Set(filtered.map(row=>row.id)), [filtered]);
  const visible = visibleSelection(selected, filtered, max);
  React.useEffect(() => {
    setSelected(previous => visibleSelection(previous, filtered, max));
  }, [filtered, max]);
  const selectOrganization = value => {setOrganization(value);setSelected([]);setError("");};
  const selectQuery = value => {setQuery(value);setSelected([]);setError("");};
  const allowed = (managed ? policy?.review_available === true : status.standard_order_review_available === true) && status.active_deployments_complete === true;
  const toggle = (id) => setSelected((previous) => previous.includes(id) ? previous.filter((value) => value !== id) :
    previous.length < max && ids.has(id) ? [...previous,id] : previous);
  const close = () => { if (!busy) {setIntent(null);setPassword("");} };
  const review = async () => {
    if (busy || request.current || !allowed) return;
    let targets;
    try { targets = bindOrganizationTargets(prepareOrderTargets(status, visible, managed), filtered, organization); }
    catch (err) {setError(err.message);return;}
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);setError("");setMessage("");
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
      if (mounted.current) setBusy(false);
    }
  };
  const confirm = async (event) => {
    event.preventDefault();
    if (busy || request.current || !intent || !password || !allowed) return;
    let targets;
    try {
      targets = bindOrganizationTargets(prepareOrderTargets(status, intent.targets.map(row=>row.client_id), managed), filtered, organization);
      if (intent.scopeKey !== organization || intent.authority.revision !== status.revision ||
          JSON.stringify(targets)!==JSON.stringify(intent.targets)) throw new Error("Klientvalget, organisationen eller releasekontrollen er ændret");
    } catch (err) {setError(err.message);setIntent(null);setPassword("");return;}
    const controller = new AbortController();
    request.current = controller;
    const body = {target_release_id:targetId, expected_bundle_sha256:intent.authority.bundle_sha256,
      expected_revision:intent.authority.revision, organization_scope:intent.scope, targets, confirmed:true, password};
    setPassword("");setBusy(true);setError("");
    try {
      const {data} = await client.post(orderPath, body, {signal:controller.signal});
      verifyOrderResult(data, targets, targetId);
      if (!mounted.current || controller.signal.aborted) return;
      setSelected([]);setMessage(targets.length + " opdatering(er) bestilt. Følg den faktiske status nedenfor.");
    } catch (err) {
      if (mounted.current && !controller.signal.aborted) setError((err?.message || "Bestillingens resultat er ukendt") + " Hent status før et nyt forsøg.");
    } finally {
      body.password = "";
      if (request.current === controller) request.current = null;
      if (mounted.current) {
        setIntent(null);setBusy(false);
        // A request interrupted after commit is not safe to retry blindly.
        await onAuthorized?.();
      }
    }
  };
  return <Paper elevation={0} sx={{p:{xs:2,md:2.5},borderRadius:2,bgcolor:"rgba(15,23,42,0.74)",border:"1px solid rgba(148,163,184,0.30)"}}>
    <Stack spacing={2}>
      <Typography variant="h6" fontWeight={850}>{managed ? "ClientFlow-opdatering til " + targetVersion : "Installer standardrelease"}</Typography>
      <Typography color="text.secondary">Vælg klienter enkeltvis eller efter organisation. Backend kontrollerer den præcise releasepakke, online-version og samtidige opdateringer inden bestilling.</Typography>
      {!allowed && <Alert severity="warning">Udrulning er lukket, eller klientstatus er ufuldstændig. Ingen installation kan bestilles.</Alert>}
      <Stack direction={{xs:"column",sm:"row"}} gap={1.5}>
        <TextField fullWidth size="small" label="Søg klient" value={query} disabled={busy || Boolean(intent)} onChange={(event)=>selectQuery(event.target.value)} />
        <TextField select size="small" label="Organisation" value={organization} disabled={busy || Boolean(intent)} onChange={(event)=>selectOrganization(event.target.value)} sx={{minWidth:200}}>
          <MenuItem value="all">Alle organisationer</MenuItem>
          {organizations.map(([key,name])=><MenuItem key={key} value={key}>{name}</MenuItem>)}
        </TextField>
      </Stack>
      <Stack direction="row" gap={1} alignItems="center" flexWrap="wrap">
        <Chip label={visible.length + " / " + max + " valgt"} />
        <Button size="small" disabled={!allowed || busy || visible.length>=max || !filtered.length}
          onClick={()=>setSelected([...new Set([...visible,...filtered.map(row=>row.id)])].slice(0,max))}>{filtered.length > max ? "Vælg op til "+max : "Vælg alle viste klienter"}</Button>
        <Button size="small" disabled={busy || !visible.length} onClick={()=>setSelected([])}>Ryd valg</Button>
      </Stack>
      <Box sx={{maxHeight:340,overflowY:"auto",border:1,borderColor:"divider",borderRadius:2}}>
        {filtered.map((row)=><Box key={row.id} component="label" sx={{display:"flex",alignItems:"center",gap:1,p:1,borderBottom:1,borderColor:"divider"}}>
          <Checkbox checked={visible.includes(row.id)} disabled={!allowed || busy || (!visible.includes(row.id) && visible.length>=max)}
            onChange={()=>toggle(row.id)} inputProps={{"aria-label":"Vælg " + row.name}}/>
          <Box sx={{minWidth:0}}><Typography fontWeight={750}>{row.name}</Typography>
            <Typography variant="caption" color="text.secondary">{[row.organization_name,row.locality,"v"+row.reported_version].filter(Boolean).join(" · ")}</Typography></Box>
        </Box>)}
        {!filtered.length && <Typography sx={{p:2}} color="text.secondary">{allowed ? "Ingen klienter med en kompatibel rapporteret version i visningen." : "Klientvalg afventer verificeret udrulningsstatus."}</Typography>}
      </Box>
      <Typography variant="caption" color="text.secondary">{filtered.length} klienter med matchende version i visningen. Backend verificerer kompatibilitet og online-status før bestilling. Skift af organisation eller søgning rydder valget. Højst {max} klienter pr. bestilling.</Typography>
      {managed && <Typography variant="caption" color="text.secondary">Højst {policy.max_concurrent} klienter behandles samtidigt. Øvrige afventer i køen.</Typography>}
      <Typography variant="caption" color="text.secondary">Manuel rollback er ikke autoriseret.</Typography>
      {error && <Alert severity="error">{error}</Alert>}
      {message && <Alert severity="success">{message}</Alert>}
      <Button variant="contained" disabled={!allowed || busy || !visible.length} onClick={review}>Gennemgå installation af ClientFlow {targetVersion}</Button>
    </Stack>
    <Dialog open={Boolean(intent)} onClose={close} fullWidth maxWidth="sm">
      <Box component="form" onSubmit={confirm}>
        <DialogTitle>Bekræft ClientFlow-opdatering</DialogTitle>
        <DialogContent>
          <Alert severity="warning" sx={{mb:2}}>Kioskbrowseren kan blive lukket, og klienterne genstarter under opdateringen.</Alert>
          <Typography fontWeight={750}>{intent?.targets.length || 0} klienter → {targetVersion}</Typography>
          <Typography sx={{mb:2}} color="text.secondary">{intent?.names.join(", ")}</Typography>
          <TextField autoFocus fullWidth type="password" autoComplete="current-password" label="Genbekræft din adgangskode" value={password}
            onChange={(event)=>setPassword(event.target.value)} disabled={busy} />
        </DialogContent>
        <DialogActions><Button disabled={busy} onClick={close}>Tilbage</Button>
          <Button type="submit" variant="contained" disabled={!allowed || !password || busy}>Bestil opdatering</Button></DialogActions>
      </Box>
    </Dialog>
  </Paper>;
}
