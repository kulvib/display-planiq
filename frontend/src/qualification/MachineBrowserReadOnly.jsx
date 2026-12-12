import { useEffect, useRef, useState } from "react";
import { Alert, Box, Button, Paper, Stack, Typography } from "@mui/material";
import ClientFlowFleetOverview from "../pages/adminpages/ClientFlowFleetOverview";
import { ubuntuInventoryView, firmwareInventoryView } from "../utils/controlRoomPresentation.mjs";
import { ARM_EVENT, MACHINE_FRONTEND_ORIGIN, MACHINE_READ_URL, validateReadProof, validateReadProjection } from "./machineBrowserReadContract.mjs";

// A separate read-only machine surface; ordinary Control Room and Releases
// remain unchanged. The real production fleet component and inventory
// presentation functions render the selected client's actual live values.
// No machine role, user impersonation, ordinary auth/session or order control.
export default function MachineBrowserReadOnly() {
  const armed = useRef(null);
  const inFlight = useRef(null);
  const next = useRef(1);
  const [ready, setReady] = useState(false);
  const [phase, setPhase] = useState("waiting");
  const [result, setResult] = useState(null);

  useEffect(() => {
    const arm = (event) => {
      if (location.origin !== MACHINE_FRONTEND_ORIGIN || armed.current || inFlight.current) return;
      try {
        const proof = validateReadProof(event.detail);
        if (proof.sequence !== next.current) throw Error("Unexpected sequence");
        armed.current = proof;
        setReady(true);
      } catch {
        armed.current = null;
        setReady(false);
        setResult(null);
        setPhase("denied");
      }
    };
    window.addEventListener(ARM_EVENT, arm);
    return () => {
      window.removeEventListener(ARM_EVENT, arm);
      inFlight.current?.abort();
      inFlight.current = null;
      armed.current = null;
    };
  }, []);

  const read = async () => {
    if (!armed.current || inFlight.current || location.origin !== MACHINE_FRONTEND_ORIGIN) return;
    const proof = armed.current;
    armed.current = null;
    setReady(false);
    setResult(null);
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
  };

  const control = result?.projection.control;
  const release = result?.projection.release;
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
  ] : [];
  return <Box data-testid="machine-browser-surface" data-phase={phase}
    data-sequence={result?.sequence ?? 0} sx={{maxWidth:960,mx:"auto",p:3}}>
    <Stack spacing={2}>
      <Typography variant="h5">ClientFlow · Automatisk læsekvalifikation</Typography>
      <Alert severity="info">Afgrænset teknisk visning. Ingen brugerlogin, releasehandling eller fysisk godkendelse.</Alert>
      <Button data-testid="machine-browser-refresh" disabled={!ready || phase === "reading"}
        variant="outlined" onClick={() => void read()}>Opdater verificeret læsning</Button>
      {phase === "denied" && <Alert severity="error">Læsning afvist</Alert>}
      {phase === "pending" && <Alert severity="warning">Afventer aktuel kvalifikationsidentitet</Alert>}
      {result && <>
        <Paper sx={{p:2}}><Stack spacing={1}>
          {values.map(([id,label,value]) => <Stack key={id} direction="row" spacing={2}>
            <Typography>{label}</Typography><Typography data-testid={"machine-"+id}>{value}</Typography>
          </Stack>)}
        </Stack></Paper>
        <Typography data-testid="machine-stable-version">Standardversion: {release.stable_version}</Typography>
        <ClientFlowFleetOverview clients={[release.client]} stableVersion={release.stable_version}
          activeRows={[]} activeComplete={true} managedPolicy={null} />
      </>}
    </Stack>
  </Box>;
}
