import { useCallback, useEffect, useRef, useState } from "react";
import { Alert, Box, Grid, Paper, Stack, Typography } from "@mui/material";
import AdminRefreshButton from "../components/AdminRefreshButton";
import {ReleaseCatalogSummary, ReleaseActionStatus, ReleaseFleetAccordion, ReleaseHistoryAccordion} from "../pages/adminpages/ClientFlowReleaseReadSurface";
import {releaseOperationHistory} from "../pages/adminpages/clientflowDeploymentHistory.mjs";
import {restrictedControlRows} from "../utils/controlRoomReadValues.mjs";
import {ControlRoomDiagnosticRow, BrowserRefreshIntervalField} from "../pages/clientdetailspage/ControlRoomReadPrimitives";
import { ARM_EVENT, automaticRefreshDelayMs, MACHINE_FRONTEND_ORIGIN, MACHINE_READ_URL, validateReadProof, validateReadProjection, finishRejectedRead } from "./machineBrowserReadContract.mjs";

// A separate read-only machine surface; ordinary Control Room and Releases
// remain unchanged. The real production fleet component and inventory
// presentation functions render the selected client's actual live values.
// No machine role, user impersonation, ordinary auth/session or order control.
export default function MachineBrowserReadOnly() {
  const armed = useRef(null);
  const inFlight = useRef(null);
  const next = useRef(1);
  const autoTimer = useRef(null);
  const refreshDelay = useRef(null);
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
        const rejectedPhase = await finishRejectedRead(response);
        if (!controller.signal.aborted) setPhase(rejectedPhase);
        return;
      }
      const value = validateReadProjection(await response.json(), proof.sequence);
      if (controller.signal.aborted) return;
      if (proof.sequence === 1) refreshDelay.current = automaticRefreshDelayMs(value);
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
          if (!Number.isSafeInteger(refreshDelay.current)) throw Error("Missing first read");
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
          }, refreshDelay.current);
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
  const values = control ? restrictedControlRows(control) : [];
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
        <Paper sx={{p:2}} data-testid="machine-control-surface">
          <Stack spacing={2}>
            <Typography fontWeight={850}>Control Room · afgrænsede læseværdier</Typography>
            <Grid container spacing={0.85}>
              {values.map(row=><ControlRoomDiagnosticRow key={row.proofKey} row={row} level={row.level}/>)}
            </Grid>
            <BrowserRefreshIntervalField value={String(control.browser_refresh_interval_sec)} disabled proofKey="refresh_interval"/>
          </Stack>
        </Paper>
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
