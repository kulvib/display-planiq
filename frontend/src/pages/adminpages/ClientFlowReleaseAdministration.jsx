import * as React from "react";
import {
  Accordion, AccordionDetails, AccordionSummary, Alert, Box, Button, Chip, CircularProgress, Dialog,
  DialogActions, DialogContent, DialogTitle, Divider, Paper, Stack, Typography,
} from "@mui/material";
import ExpandMoreIcon from "@mui/icons-material/ExpandMore";
import client from "../../api/client";
import { assertActiveAuthSession, getAuthSessionSignal, createReleaseAdministrationRealtimeCapability, waitForControlRoomRealtime, cancelClientflowDeployment } from "../../api";
import { createRealtimeRequestScope, realtimeRetryDelayMs, waitForRealtimeRetry } from "../../utils/controlRoomRealtimeLifecycle.mjs";
import AdminRefreshButton from "../../components/AdminRefreshButton";
import ClientFlowDeploymentHistory, { ClientFlowOperationHistory, ClientFlowActiveRollback } from "./ClientFlowDeploymentHistory";
import ClientFlowFleetOverview from "./ClientFlowFleetOverview";
import ClientFlowStandardOrderPanel from "./ClientFlowStandardOrderPanel";
import ClientFlowManagedAcceptancePanel from "./ClientFlowManagedAcceptancePanel";
import ClientFlowQualificationPanel from "./ClientFlowQualificationPanel";
import ClientFlowLocalRepairPanel from "./ClientFlowLocalRepairPanel";
import ClientFlowRetentionPanel from "./ClientFlowRetentionPanel";
import ClientFlowRollbackPanel from "./ClientFlowRollbackPanel";
import ClientFlowRotationInventoryPanel from "./ClientFlowRotationInventoryPanel";
import { validateStandardBaselineResponse } from "./clientflowStandardOrders.mjs";
import { CANCELLABLE_STATES, releaseOperationHistory, activeRollbackHistory } from "./clientflowDeploymentHistory.mjs";
import { rollbackQueueRefreshDelay } from "./clientflowRollbackPreview.mjs";

import { pageShellSx } from "../../utils/layoutStyles";
import { releasePanelSx, releaseFieldSx, releaseActionsSx } from "./clientflowReleaseSurface.mjs";

const RELEASE_PATH = "/api/clientflow/release-administration";
const EMPTY_CLIENTS = Object.freeze([]);
const panelSx = releasePanelSx;
/** Managed release status, explicit orders and cancellation; historical pilots are not rendered. */
export default function ClientFlowReleaseAdministration({engineering = false} = {}) {
  const historyHeadingId = React.useId();
  const [status, setStatus] = React.useState(null);
  const [loading, setLoading] = React.useState(true);
  const [submitting, setSubmitting] = React.useState(false);
  const [error, setError] = React.useState("");
  const [message, setMessage] = React.useState("");
  const [intent, setIntent] = React.useState(null);
  const [dialogError, setDialogError] = React.useState("");
  const [activeVisibleCount, setActiveVisibleCount] = React.useState(20);
  const [rollbackVisibleCount, setRollbackVisibleCount] = React.useState(20);
  const [historyVisibleCount, setHistoryVisibleCount] = React.useState(3);
  const controllerRef = React.useRef(null);
  const rollbackExpiryDeadline = React.useRef(Infinity);
  const [liveStatus, setLiveStatus] = React.useState("connecting");
  const [lastVerifiedAt, setLastVerifiedAt] = React.useState(null);

  const refresh = React.useCallback(async () => {
    controllerRef.current?.abort();
    const controller = new AbortController();
    const authSignal = getAuthSessionSignal();
    if (authSignal?.aborted) return;
    const onLogout = () => controller.abort();
    authSignal?.addEventListener("abort", onLogout, { once: true });
    controllerRef.current = controller;
    setLoading(true);
    try {
      const { data } = await client.get(RELEASE_PATH, { signal: controller.signal });
      if (controller.signal.aborted) return;
      if (data?.managed_catalog !== true) throw new Error("Managed standardkatalog kræves");
      const checked = validateStandardBaselineResponse(data);
      if (checked.pending_recoveries_complete === true && (!Array.isArray(checked.pending_recoveries) || checked.pending_recoveries.length > 1000)) throw new Error("Ugyldig recoveryoversigt");
      // Server-observed TTL converted to a monotonic browser deadline.
      // Refresh only on the already-existing realtime wait boundary.
      rollbackExpiryDeadline.current = performance.now() + rollbackQueueRefreshDelay(checked);
      setStatus(checked);
      setLastVerifiedAt(new Date().toISOString());
      setError("");
      return true;
    } catch (err) {
      if (controller.signal.aborted || err?.name === "AbortError") return false;
      rollbackExpiryDeadline.current = Infinity;
      setStatus(null); // Any unavailable or unexpected policy is a HARD STOP.
      setError(err?.message || "Releaseadministrationen kunne ikke hentes");
      return false;
    } finally {
      authSignal?.removeEventListener("abort", onLogout);
      if (!controller.signal.aborted) setLoading(false);
    }
  }, []);

  React.useEffect(() => {
    // Freeze the reviewed selection/revision while a confirmation is open.
    // The existing server-side revision check remains authoritative.
    if (submitting || intent) {
      setLiveStatus("paused");
      return undefined;
    }
    let scope = null;
    const stop = () => {
      scope?.cancel();
      scope = null;
      controllerRef.current?.abort();
    };
    const start = () => {
      stop();
      if (document.visibilityState === "hidden") {
        setLiveStatus("paused");
        return;
      }
      const currentScope = createRealtimeRequestScope(getAuthSessionSignal());
      scope = currentScope;
      const { signal } = currentScope;
      const run = async () => {
        let capability = null;
        let generation = 0;
        let failures = 0;
        let attemptedSnapshot = false;
        setLiveStatus("connecting");
        while (!signal.aborted) {
          try {
            assertActiveAuthSession(signal);
            if (!capability) {
              const issued = await createReleaseAdministrationRealtimeCapability(signal);
              if (signal.aborted) break;
              capability = issued?.capability;
              generation = Number(issued?.generation);
              if (!capability || !Number.isSafeInteger(generation) || generation < 0) {
                throw new Error("Release-realtime-capability mangler");
              }
              attemptedSnapshot = true;
              const snapshotOk = await refresh();
              if (signal.aborted) break;
              if (!snapshotOk) throw new Error("Release-status kunne ikke verificeres");
              setLiveStatus("active");
            }
            const result = await waitForControlRoomRealtime(capability, generation, 25, signal);
            if (signal.aborted) break;
            const next = Number(result?.generation);
            if (!Number.isSafeInteger(next) || next < 0) throw new Error("Ugyldig release-realtime-status");
            if (next < generation) {
              setLiveStatus("connecting");
              capability = null; // process restart; re-subscribe and resync
              continue;
            }
            failures = 0;
            if (result?.changed === true || next > generation ||
                performance.now() >= rollbackExpiryDeadline.current) {
              generation = next;
              if (!await waitForRealtimeRetry(750, signal)) break;
              if (!await refresh()) throw new Error("Release-status kunne ikke verificeres");
            }
          } catch (error) {
            capability = null;
            if (signal.aborted || error?.name === "AbortError") break;
            setLiveStatus("unavailable");
            if (!attemptedSnapshot) {
              attemptedSnapshot = true;
              await refresh();
            }
            if (error?.status === 403 || signal.aborted) break;
            failures += 1;
            await waitForRealtimeRetry(realtimeRetryDelayMs(failures, error), signal);
          }
        }
      };
      void run();
    };
    start();
    document.addEventListener("visibilitychange", start);
    return () => {
      document.removeEventListener("visibilitychange", start);
      stop();
    };
  }, [refresh, submitting, intent]);

  const available = status?.available_clients ?? EMPTY_CLIENTS;
  const release = status?.available_releases[0];
  const activeRows = status?.active_deployments ?? EMPTY_CLIENTS;
  const activeComplete = status?.active_deployments_complete === true;
  const activeIds = React.useMemo(() => new Set(activeRows.map((row) => row.id)), [activeRows]);
  const recentRows = (status ? (status.recent_deployments ?? EMPTY_CLIENTS) : EMPTY_CLIENTS).filter((row) => !activeIds.has(row.id));
  const operationHistory = releaseOperationHistory(recentRows, status?.recent_rollbacks, status?.recent_rollbacks_verified);
  const recentOperations = operationHistory.rows;
  const rollbackStatus = activeRollbackHistory(status);
  const recentProblems = recentOperations.filter(({item}) => ["failed", "recovery_failed", "rolled_back"].includes(item.state)).length;
  const openCancelDeployment = (row) => {
    if (!activeComplete || submitting || loading || !CANCELLABLE_STATES.has(row.state)) return;
    if (!activeRows.some((item) => item.id === row.id && CANCELLABLE_STATES.has(item.state))) return;
    setDialogError("");
    setIntent({ action: "cancel-deployment", deployment: row });
  };
  const closeDialog = () => {
    if (submitting) return;
    setIntent(null);
    setDialogError("");
  };
  const confirmAction = async (event) => {
    event.preventDefault();
    if (!status || submitting || intent?.action !== "cancel-deployment") return;
    setSubmitting(true);
    setDialogError("");
    setMessage("");
    try {
      const row = activeRows.find((item) => item.id === intent.deployment.id);
      if (!activeComplete || !row || !CANCELLABLE_STATES.has(row.state)) throw new Error("Opdateringen kan ikke længere annulleres. Hent ny status.");
      const result = await cancelClientflowDeployment(row.id, "Annulleret af superadministrator i releaseadministrationen");
      if (result?.id !== row.id || result?.state !== "cancelled") throw new Error("Annulleringen er ikke bekræftet. Hent ny status.");
      setMessage("Opdateringen er annulleret af backend.");
      setIntent(null);
      await refresh();
    } catch (err) {
      setDialogError(err?.message || "Handlingen kunne ikke gennemføres");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Stack spacing={2} sx={engineering ? {...pageShellSx,...releaseFieldSx} : releaseFieldSx}>
      <Paper elevation={0} sx={panelSx}>
        <Box sx={{ display: "flex", width: "100%", alignItems: "center", justifyContent: "space-between", gap: 2, flexWrap: "wrap" }}>
          <Box sx={{ flex: "1 1 320px", minWidth: 0 }}>
            <Typography variant="h5" fontWeight={900}>{engineering ? "ClientFlow · Releasekvalifikation" : "ClientFlow · Releases"}</Typography>
            <Typography variant="body2" color="text.secondary" aria-live="polite" sx={{ mt: 0.5 }}>
              {liveStatus === "active" ? (loading ? "Opdaterer verificeret status …" : "Automatisk status aktiv") : liveStatus === "paused" ? "Automatisk status på pause" : liveStatus === "connecting" ? "Opretter live status …" : "Automatisk status afbrudt – Opdater kan bruges manuelt"}
            </Typography>
            <Stack direction="row" gap={1} alignItems="center" flexWrap="wrap" sx={{mt:1}}>
              <Chip size="small" variant="outlined"
                color={liveStatus === "active" && !loading && status ? "success" :
                  liveStatus === "unavailable" ? "error" : "warning"}
                label={liveStatus === "active" && !loading && status ? "Live-status aktiv" :
                  liveStatus === "unavailable" ? "Live-status afbrudt" : "Status afventer synkronisering"}/>
              {status && lastVerifiedAt && <Typography variant="caption" color="text.secondary">
                Senest hentet: {new Date(lastVerifiedAt).toLocaleString("da-DK",{timeZone:"Europe/Copenhagen"})}
              </Typography>}
            </Stack>
          </Box>
          <Box sx={{ ml: "auto", flexShrink: 0 }}>
            <AdminRefreshButton onClick={() => void refresh()} loading={loading} disabled={submitting} ariaLabel="Opdater ClientFlow releaseadministration" />
          </Box>
        </Box>
      </Paper>
      {error && <Alert severity="error">{error}</Alert>}
      {message && <Alert severity="success">{message}</Alert>}
      {!status ? (loading ? <Box sx={{ p: 3 }}><CircularProgress aria-label="Henter releaseadministration" /></Box>
        : <Alert severity="error">Release- og klientdata er ikke verificeret. Alle handlinger er spærret.</Alert>) : (
        <>
          <Paper elevation={0} sx={panelSx}>
            <Box sx={{display:"flex",alignItems:"center",flexWrap:"wrap",columnGap:3,rowGap:1}}>
              <Typography variant="body2" fontWeight={750}>Standardversion: {status.stable_version}</Typography>
              <Typography variant="body2" color="text.secondary">{available.length} {available.length === 1 ? "klient" : "klienter"}</Typography>
            </Box>
          </Paper>
          {status.pending_recoveries_complete !== true && <Alert severity="warning">Aktuelle recoveryopgaver kunne ikke verificeres. Hent status igen.</Alert>}
          {engineering && status.pending_recoveries_complete === true && <ClientFlowLocalRepairPanel rows={status.pending_recoveries} onChanged={refresh} />}
          {!engineering && status.pending_recoveries_complete === true && status.pending_recoveries.length > 0 && <Alert severity="warning">En klient kræver teknisk recovery. Kontakt den releaseansvarlige; bestil ikke en ny opdatering for at løse fejlen.</Alert>}
          {status.managed_catalog && status.closed_standard_transition_pending && <Alert severity="info">{engineering ? "Standardpromovering afventer verificeret, lukket databasebinding. Ingen nye opdateringer kan bestilles." : "En ny release klargøres. Opdatering er midlertidigt ikke tilgængelig."}</Alert>}
          <Box component="section" aria-label="Releasehandlinger" sx={releaseActionsSx}>
            {!engineering && status.managed_rollout && <ClientFlowStandardOrderPanel managed key={"update:" + (status.receipt_actor_id ?? "unverified")} status={status} statusAvailable={liveStatus === "active" && !loading} onAuthorized={refresh} />}
            <ClientFlowRollbackPanel clients={available} key={"rollback:" + (status.receipt_actor_id ?? "unverified")} refreshSignal={status} statusAvailable={liveStatus === "active" && !loading} pendingRows={status.pending_rollbacks} pendingComplete={status.pending_rollbacks_complete} onChanged={refresh} engineering={engineering} />
          </Box>
          <Paper elevation={0} sx={panelSx}>
            <Typography variant="h6" fontWeight={850} sx={{mb:2}}>Handlingsstatus</Typography>
            {(liveStatus !== "active" || loading) && <Alert severity="warning" sx={{mb:2}}>
              Viser senest verificerede snapshot. Aktuel handlingsstatus kan have ændret sig.
            </Alert>}
            <Typography variant="subtitle1" fontWeight={750} sx={{ mb: 1 }}>Aktive opdateringer {activeComplete ? `(${activeRows.length})` : ""}</Typography>
            {!activeComplete && <Alert severity="warning" sx={{ mb: 1 }}>Den fulde aktive status er ikke tilgængelig. Ingen annullering kan bestilles her.</Alert>}
            {activeComplete && activeRows.length === 0 ? <Typography color="text.secondary">Ingen aktive opdateringer.</Typography> :
              <ClientFlowDeploymentHistory rows={activeRows.slice(0, activeVisibleCount)} onCancel={activeComplete ? openCancelDeployment : undefined} busy={submitting || loading} />}
            {activeRows.length > activeVisibleCount && <Button onClick={() => setActiveVisibleCount((count) => count + 20)}>Vis flere aktive opdateringer</Button>}
            <Divider sx={{my:2,borderColor:"rgba(148,163,184,0.45)"}} />
            <Typography variant="subtitle1" fontWeight={750} sx={{mb:1}}>Aktive rollbacks {rollbackStatus.verified ? `(${rollbackStatus.rows.length})` : ""}</Typography>
            {!rollbackStatus.verified ? <Alert severity="warning">Aktiv rollbackstatus kunne ikke verificeres.</Alert> : rollbackStatus.rows.length === 0 ? <Typography color="text.secondary">Ingen aktive rollbacks.</Typography> :
              <Stack spacing={1}>{rollbackStatus.rows.slice(0,rollbackVisibleCount).map(row=>
                <ClientFlowActiveRollback key={row.id} row={row}/>)}</Stack>}
            {rollbackStatus.rows.length > rollbackVisibleCount && <Button onClick={()=>setRollbackVisibleCount(count=>count+20)}>Vis flere aktive rollbacks</Button>}
            <Divider sx={{my:2,borderColor:"rgba(148,163,184,0.45)"}} />
            <Typography variant="subtitle1" fontWeight={750} sx={{mb:1}}>{operationHistory.rollbackVerified ? "Seneste afsluttede handling" : "Seneste kendte afsluttede handling"}</Typography>
            {!operationHistory.rollbackVerified && <Alert severity="warning" sx={{mb:1}}>Rollbackhistorik kunne ikke verificeres. Opdateringshistorikken vises fortsat.</Alert>}
            <ClientFlowOperationHistory rows={recentOperations.slice(0, 1)} />
          </Paper>
          <Accordion disableGutters defaultExpanded={false} sx={panelSx}>
            <AccordionSummary expandIcon={<ExpandMoreIcon />}><Typography fontWeight={850}>Klientoversigt ({available.length})</Typography></AccordionSummary>
            <AccordionDetails sx={{p:0}}>
              <ClientFlowFleetOverview clients={available} release={release} stableVersion={status.stable_version} activeRows={activeRows} activeComplete={activeComplete} managedPolicy={status.managed_rollout} />
            </AccordionDetails>
          </Accordion>
          {engineering && status.managed_rollout && !status.managed_rollout.review_available && !status.closed_standard_transition_pending && status.stable_release_id !== status.managed_rollout.target_release_id && <ClientFlowManagedAcceptancePanel status={status} onAccepted={refresh} />}
          {engineering && <Accordion disableGutters defaultExpanded={false} sx={panelSx}>
            <AccordionSummary expandIcon={<ExpandMoreIcon />}><Typography fontWeight={850}>Tekniske releasekontroller og recovery</Typography></AccordionSummary>
            <AccordionDetails sx={{p:0}}>
              <Stack spacing={1.5}>
                <Typography variant="caption" color="text.secondary">Kontrolrevision {status.revision}</Typography>
                {status.managed_rollout && (
                  <Box sx={{p:1.5,border:"1px solid rgba(148,163,184,0.30)",borderRadius:2}}>
                    <Typography fontWeight={750}>Registrerede direkte opdateringsveje</Typography>
                    {status.managed_rollout.compatibility ? (
                      <Stack spacing={1} sx={{mt:1}}>
                        <Typography variant="body2" color="text.secondary">
                          Mål {status.managed_rollout.target_version} · {status.managed_rollout.compatibility.requires_reboot ? "Genstart kræves" : "Genstart ikke krævet"}.
                          Registrering er ikke en installationsgodkendelse. Registerretention er ikke bevis for fysisk lagerstatus.
                        </Typography>
                        <Box sx={{maxHeight:240,overflowY:"auto"}}>
                          {status.managed_rollout.compatibility.sources.map(source => (
                            <Stack key={source.release_id} direction="row" gap={1} flexWrap="wrap" alignItems="center" sx={{py:0.5}}>
                              <Typography variant="body2">{source.version} → {status.managed_rollout.target_version}</Typography>
                              <Chip size="small" variant="outlined" label={source.retained_in_registry ? "Omfattet af lagerretention" : "Ikke omfattet af lagerretention"} />
                            </Stack>
                          ))}
                        </Box>
                      </Stack>
                    ) : <Alert severity="info" sx={{mt:1}}>Kompatibilitetsmatricen er endnu ikke tilgængelig fra backend.</Alert>}
                  </Box>
                )}
                <ClientFlowRetentionPanel clients={available} onChanged={refresh} />
                <ClientFlowRotationInventoryPanel clients={available} refreshSignal={status} />
                {status.qualification_review_available === true && <ClientFlowQualificationPanel status={status} onPrepared={refresh} />}
              </Stack>
            </AccordionDetails>
          </Accordion>}
          <Accordion disableGutters defaultExpanded={false} sx={panelSx}>
            <AccordionSummary id={historyHeadingId} aria-controls={historyHeadingId+"-panel"} aria-label="Afsluttede handlinger · historik" expandIcon={<ExpandMoreIcon />}><Typography fontWeight={850}>Afsluttede handlinger · historik</Typography></AccordionSummary>
            <AccordionDetails sx={{ p: 0 }}>
            <Stack direction="row" alignItems="center" justifyContent="space-between" flexWrap="wrap" gap={1} mb={1}>
              <Typography fontWeight={750}>Tidligere resultater</Typography>
              {recentProblems > 0 && <Chip size="small" color="warning" variant="outlined" label={`${recentProblems} fejl eller tilbageførsler i historikken`} />}
            </Stack>
            {recentOperations.length <= 1 && <Typography color="text.secondary">Ingen yderligere kendte afsluttede handlinger.</Typography>}
            {recentOperations.length > 1 && <Box sx={{ mt: 1.5 }}>
              <ClientFlowOperationHistory rows={recentOperations.slice(1, historyVisibleCount)} />
            </Box>}
            {recentOperations.length > historyVisibleCount && <Button size="small" sx={{ mt: 1 }} onClick={() => setHistoryVisibleCount((count) => count + 10)}>Vis flere handlinger ({recentOperations.length - historyVisibleCount})</Button>}
            {historyVisibleCount > 3 && <Button size="small" sx={{ mt: 1 }} onClick={() => setHistoryVisibleCount(3)}>Vis færre</Button>}
            </AccordionDetails>
          </Accordion>
        </>
      )}
      <Dialog open={Boolean(intent)} onClose={closeDialog} fullWidth maxWidth="sm">
        <Box component="form" onSubmit={confirmAction}>
          <DialogTitle>Annullér ClientFlow-opdatering</DialogTitle>
          <DialogContent>
            {intent?.deployment && <Alert severity="warning" sx={{ mb: 2 }}>{intent.deployment.client_name || `Klient #${intent.deployment.client_id}`} · ClientFlow {intent.deployment.target_version}. Backend tillader kun annullering før aktivering. Dette er ikke rollback.</Alert>}
            {dialogError && <Alert severity="error" sx={{ mb: 2 }}>{dialogError}</Alert>}
          </DialogContent>
          <DialogActions>
            <Button onClick={closeDialog} disabled={submitting}>Tilbage</Button>
            <Button type="submit" variant="contained" disabled={submitting || !intent?.deployment}>{submitting ? "Gemmer …" : "Bekræft annullering"}</Button>
          </DialogActions>
        </Box>
      </Dialog>
    </Stack>
  );
}
