import { useCallback, useEffect, useRef, useState } from "react";
import { Alert, Box, Paper, Stack, Typography } from "@mui/material";
import AdminRefreshButton from "../components/AdminRefreshButton";
import {ReleaseCatalogSummary, ReleaseActionStatus, ReleaseFleetAccordion, ReleaseHistoryAccordion} from "../pages/adminpages/ClientFlowReleaseReadSurface";
import {releaseOperationHistory} from "../pages/adminpages/clientflowDeploymentHistory.mjs";
import { ubuntuInventoryView, firmwareInventoryView, diagnosticServiceLevel } from "../utils/controlRoomPresentation.mjs";
import { ARM_EVENT, AUTO_REFRESH_MS, MACHINE_FRONTEND_ORIGIN, MACHINE_READ_URL, validateReadProof, validateReadProjection } from "./machineBrowserReadContract.mjs";

// A separate read-only machine surface; ordinary Control Room and Releases
// remain unchanged. The real production fleet component and inventory
// presentation functions render the selected client's actual live values.
// No machine role, user impersonation, ordinary auth/session or order control.
export default function MachineBrowserReadOnly() {
  const armed = useRef(null);
  const inFlight = useRef(null);
  const next = useRef(1);
  const autoTimer = useRef(null);
  const [ready, setReady] = useState(false);
  const [phase, setPhase] = useState("waiting");
  const [result, setResult] = useState(null);
  const [readMode, setReadMode] = useState("");
  const [historyVisibleCount,setHistoryVisibleCount] = useState(3);

  const read = useCallback(async (mode) => {
    if (!armed.current || inFlight.current || location.origin !== MACHINE_FRONTEND_ORIGIN) return;
    const proof = armed.current;
    if (proof.sequence !== (mode === "manual" ? 1 : 2) ||
        (mode === "automatic" && document.visibilityState !== "visible")) return;
    setReadMode(mode);
    armed.current = null;
    setReady(false);
    setResult(null);
    setHistoryVisibleCount(3);
    setPhase("reading");
    const controller = new AbortController();
    inFlight.current = controller;
    try {
      const response = await fetch(MACHINE_READ_URL, {method:"POST",
        headers:{"Content-Type":"application/json","Accept":"application/json"},
        body:JSON.stringify(proof), credentials:"omit", cache:"no-store", redirect:"error",
        signal:AbortSignal.any([controller.signal, AbortSignal.timeout(30000)])});
      if (!response.ok) {
        setPhase([409,429].includes(response.status) ? "pending" : "denied");
        return;
      }
      const value = validateReadProjection(await response.json(), proof.sequence);
      if (controller.signal.aborted) return;
      next.current += 1;
      setResult(value);
      setPhase("observed");
    } catch {
      if (!controller.signal.aborted) setPhase("denied");
    } finally {
      if (inFlight.current === controller) inFlight.current = null;
    }
  }, []);

  useEffect(() => {
    const cancelAutomatic = () => {
      if (document.visibilityState === "visible" ||
          (autoTimer.current === null && !(inFlight.current && next.current === 2))) return;
      clearTimeout(autoTimer.current);
      autoTimer.current = null;
      armed.current = null;
      inFlight.current?.abort();
      setReady(false);
      setResult(null);
      setPhase("pending");
    };
    const arm = (event) => {
      if (location.origin !== MACHINE_FRONTEND_ORIGIN || armed.current || inFlight.current ||
          autoTimer.current !== null) return;
      try {
        const proof = validateReadProof(event.detail);
        if (proof.sequence !== next.current) throw Error("Unexpected sequence");
        if (proof.sequence === 2 && document.visibilityState !== "visible") {
          setPhase("pending");
          return;
        }
        armed.current = proof;
        if (proof.sequence === 1) {
          setReady(true);
        } else {
          // The second signed read is owned by the mounted, visible page.
          // No second click, no polling loop and no reusable credential.
          setReady(false);
          setPhase("refresh_scheduled");
          autoTimer.current = window.setTimeout(() => {
            autoTimer.current = null;
            if (document.visibilityState !== "visible") {
              armed.current = null;
              setResult(null);
              setPhase("pending");
              return;
            }
            void read("automatic");
          }, AUTO_REFRESH_MS);
        }
      } catch {
        armed.current = null;
        setReady(false);
        setResult(null);
        setPhase("denied");
      }
    };
    window.addEventListener(ARM_EVENT, arm);
    document.addEventListener("visibilitychange", cancelAutomatic);
    return () => {
      window.removeEventListener(ARM_EVENT, arm);
      document.removeEventListener("visibilitychange", cancelAutomatic);
      clearTimeout(autoTimer.current);
      autoTimer.current = null;
      inFlight.current?.abort();
      inFlight.current = null;
      armed.current = null;
    };
  }, [read]);

  const control = result?.projection.control;
  const release = result?.projection.release;
  const history = release ? releaseOperationHistory(release.history.updates, release.history.rollbacks, true) : null;
  const releaseStatus = release ? {stable_version:release.stable_version,managed_rollout:null} : null;
  const values = control ? [
    ["client_version","ClientFlow",control.client_version],
    ["ubuntu_version","Ubuntu",control.ubuntu_version],
    ["ubuntu_inventory","Ubuntu-opdateringer",ubuntuInventoryView(control).label],
    ["firmware_inventory","Firmware",firmwareInventoryView(control).label],
    ["network","Netværk",control.network_has_connection ? "Forbundet" : "Ikke verificeret"],
    ["fullscreen","Browser",control.browser_fullscreen],
    ["timezone","Tidszone",control.system_timezone],
    ["ntp","Tidssynkronisering",control.ntp_enabled && control.ntp_synchronized ? "Ja" : "Nej"],
    ["refresh_interval","Browserinterval",String(control.browser_refresh_interval_sec)],
    ["status_reported_at","Seneste varige status",control.presence.status.status_reported_at],
    ["uptime","Oppetid (sek.)",control.diagnostics.uptime],
    ["diagnostics_updated_at","Diagnostik opdateret",control.diagnostics.updated_at],
    ["client_time_utc","Klientens UTC-tid",control.diagnostics.client_time_utc],
    ...Object.entries(control.diagnostics.services).map(([field,value]) =>
      [field,field,diagnosticServiceLevel(value) === "ok" ? "Aktiv" : "Ikke verificeret"]),
  ] : [];
  return <Box data-testid="machine-browser-surface" data-phase={phase}
    data-sequence={result?.sequence ?? 0} data-read-mode={readMode} sx={{maxWidth:960,mx:"auto",p:3}}>
    <Stack spacing={2}>
      <Typography variant="h5">ClientFlow · Automatisk læsekvalifikation</Typography>
      <Alert severity="info">Afgrænset teknisk visning. Ingen brugerlogin, releasehandling eller fysisk godkendelse.</Alert>
      <AdminRefreshButton ariaLabel="Opdater ClientFlow releaseadministration" disabled={!ready || phase === "reading"}
        loading={phase === "reading"} onClick={() => void read("manual")}/>
      {phase === "refresh_scheduled" && <Alert severity="info">Afventer automatisk opdatering af verificeret status</Alert>}
      {phase === "denied" && <Alert severity="error">Læsning afvist</Alert>}
      {phase === "pending" && <Alert severity="warning">Afventer aktuel kvalifikationsidentitet</Alert>}
      {result && <>
        <Paper sx={{p:2}}><Stack spacing={1}>
          {values.map(([id,label,value]) => <Stack key={id} direction="row" spacing={2}>
            <Typography>{label}</Typography><Typography data-testid={"machine-"+id}>{value}</Typography>
          </Stack>)}
        </Stack></Paper>
        <Stack data-testid="machine-release-surface" spacing={2}>
          <ReleaseCatalogSummary status={releaseStatus} fleetCount={release.fleet_count}/>
          <ReleaseActionStatus liveStatus="active" loading={false} activeRows={[]} activeComplete={true}
            rollbackStatus={{verified:true,rows:[]}} operationHistory={history} recentOperations={history.rows}/>
          <ReleaseFleetAccordion available={[release.client]} status={releaseStatus} activeRows={[]}
            activeComplete={true} fleetCount={release.fleet_count} scoped/>
          <ReleaseHistoryAccordion recentOperations={history.rows} recentProblems={0}
            historyVisibleCount={historyVisibleCount} setHistoryVisibleCount={setHistoryVisibleCount}/>
        </Stack>
      </>}
    </Stack>
  </Box>;
}
