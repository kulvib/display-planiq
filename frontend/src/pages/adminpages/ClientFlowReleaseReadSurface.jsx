import * as React from "react";
import {Accordion, AccordionDetails, AccordionSummary, Alert, Box, Button, Chip, Divider, Paper, Stack, Typography} from "@mui/material";
import ExpandMoreIcon from "@mui/icons-material/ExpandMore";
import ClientFlowDeploymentHistory, {ClientFlowOperationHistory, ClientFlowActiveRollback} from "./ClientFlowDeploymentHistory";
import ClientFlowFleetOverview from "./ClientFlowFleetOverview";
import {releasePanelSx} from "./clientflowReleaseSurface.mjs";

const panelSx = releasePanelSx;

// Pure shared presentation. No API, authentication, machine credential,
// or order authority. The ordinary page owns all optional callbacks.
export function ReleaseCatalogSummary({status, fleetCount}) {
  return (
          <Paper elevation={0} sx={panelSx}>
            <Box sx={{display:"flex",alignItems:"center",flexWrap:"wrap",columnGap:3,rowGap:1}}>
              <Typography variant="body2" fontWeight={750} data-testid="release-stable-version">Standardversion: {status.stable_version}</Typography>
              <Typography variant="body2" color="text.secondary" data-testid="release-fleet-count">{fleetCount} {fleetCount === 1 ? "klient" : "klienter"}</Typography>
            </Box>
          </Paper>
  );
}

export function ReleaseActionStatus({liveStatus, loading, activeRows, activeComplete, activeVisibleCount=20,
    setActiveVisibleCount, openCancelDeployment, submitting=false, rollbackStatus,
    rollbackVisibleCount=20, setRollbackVisibleCount, operationHistory, recentOperations}) {
  return (
          <Paper elevation={0} sx={panelSx}>
            <Typography variant="h6" fontWeight={850} sx={{mb:2}}>Handlingsstatus</Typography>
            {(liveStatus !== "active" || loading) && <Alert severity="warning" sx={{mb:2}}>
              Viser senest verificerede snapshot. Aktuel handlingsstatus kan have ændret sig.
            </Alert>}
            <Typography variant="subtitle1" fontWeight={750} sx={{ mb: 1 }} data-testid="release-active-updates">Aktive opdateringer {activeComplete ? `(${activeRows.length})` : ""}</Typography>
            {!activeComplete && <Alert severity="warning" sx={{ mb: 1 }}>Den fulde aktive status er ikke tilgængelig. Ingen annullering kan bestilles her.</Alert>}
            {activeComplete && activeRows.length === 0 ? <Typography color="text.secondary" data-testid="release-empty-updates">Ingen aktive opdateringer.</Typography> :
              <ClientFlowDeploymentHistory rows={activeRows.slice(0, activeVisibleCount)} onCancel={activeComplete ? openCancelDeployment : undefined} busy={submitting || loading} />}
            {setActiveVisibleCount && activeRows.length > activeVisibleCount && <Button onClick={() => setActiveVisibleCount((count) => count + 20)}>Vis flere aktive opdateringer</Button>}
            <Divider sx={{my:2,borderColor:"rgba(148,163,184,0.45)"}} />
            <Typography variant="subtitle1" fontWeight={750} sx={{mb:1}} data-testid="release-active-rollbacks">Aktive rollbacks {rollbackStatus.verified ? `(${rollbackStatus.rows.length})` : ""}</Typography>
            {!rollbackStatus.verified ? <Alert severity="warning">Aktiv rollbackstatus kunne ikke verificeres.</Alert> : rollbackStatus.rows.length === 0 ? <Typography color="text.secondary" data-testid="release-empty-rollbacks">Ingen aktive rollbacks.</Typography> :
              <Stack spacing={1}>{rollbackStatus.rows.slice(0,rollbackVisibleCount).map(row=>
                <ClientFlowActiveRollback key={row.id} row={row}/>)}</Stack>}
            {setRollbackVisibleCount && rollbackStatus.rows.length > rollbackVisibleCount && <Button onClick={()=>setRollbackVisibleCount(count=>count+20)}>Vis flere aktive rollbacks</Button>}
            <Divider sx={{my:2,borderColor:"rgba(148,163,184,0.45)"}} />
            <Typography variant="subtitle1" fontWeight={750} sx={{mb:1}}>{operationHistory.rollbackVerified ? "Seneste afsluttede handling" : "Seneste kendte afsluttede handling"}</Typography>
            {!operationHistory.rollbackVerified && <Alert severity="warning" sx={{mb:1}}>Rollbackhistorik kunne ikke verificeres. Opdateringshistorikken vises fortsat.</Alert>}
            <ClientFlowOperationHistory rows={recentOperations.slice(0, 1)} />
          </Paper>
  );
}

export function ReleaseFleetAccordion({available, status, release, activeRows, activeComplete, fleetCount=available.length, scoped=false}) {
  return (
          <Accordion disableGutters defaultExpanded={false} sx={panelSx}>
            <AccordionSummary data-testid="release-fleet-toggle" expandIcon={<ExpandMoreIcon />}><Typography fontWeight={850}>Klientoversigt ({fleetCount})</Typography></AccordionSummary>
            <AccordionDetails sx={{p:0}}>
              {scoped && <Alert severity="info">Afgrænset til den valgte klient.</Alert>}
              <ClientFlowFleetOverview clients={available} release={release} stableVersion={status.stable_version} activeRows={activeRows} activeComplete={activeComplete} managedPolicy={status.managed_rollout} />
            </AccordionDetails>
          </Accordion>
  );
}

export function ReleaseHistoryAccordion({recentOperations, recentProblems, historyVisibleCount, setHistoryVisibleCount}) {
  const historyHeadingId = React.useId();
  return (
          <Accordion disableGutters defaultExpanded={false} sx={panelSx}>
            <AccordionSummary id={historyHeadingId} aria-controls={historyHeadingId+"-panel"} aria-label="Afsluttede handlinger · historik" data-testid="release-history-toggle" expandIcon={<ExpandMoreIcon />}><Typography fontWeight={850}>Afsluttede handlinger · historik</Typography></AccordionSummary>
            <AccordionDetails sx={{ p: 0 }}>
            <Stack direction="row" alignItems="center" justifyContent="space-between" flexWrap="wrap" gap={1} mb={1}>
              <Typography fontWeight={750}>Tidligere resultater</Typography>
              {recentProblems > 0 && <Chip size="small" color="warning" variant="outlined" label={`${recentProblems} fejl eller tilbageførsler i historikken`} />}
            </Stack>
            {recentOperations.length <= 1 && <Typography color="text.secondary">Ingen yderligere kendte afsluttede handlinger.</Typography>}
            {recentOperations.length > 1 && <Box sx={{ mt: 1.5 }}>
              <ClientFlowOperationHistory rows={recentOperations.slice(1, historyVisibleCount)} />
            </Box>}
            {recentOperations.length > historyVisibleCount && <Button data-testid="release-history-more" size="small" sx={{ mt: 1 }} onClick={() => setHistoryVisibleCount((count) => count + 10)}>Vis flere handlinger ({recentOperations.length - historyVisibleCount})</Button>}
            {historyVisibleCount > 3 && <Button data-testid="release-history-less" size="small" sx={{ mt: 1 }} onClick={() => setHistoryVisibleCount(3)}>Vis færre</Button>}
            </AccordionDetails>
          </Accordion>
  );
}
