import * as React from "react";
import { Alert, Box, Button, Chip, Divider, Stack, Typography } from "@mui/material";
import CheckCircleIcon from "@mui/icons-material/CheckCircle";
import ErrorIcon from "@mui/icons-material/Error";
import PendingActionsIcon from "@mui/icons-material/PendingActions";
import { CANCELLABLE_STATES, DEPLOYMENT_STEPS, deploymentPresentation, deploymentProgress, rollbackProgress, rollbackStatusPresentation, rollbackSourcePresentation } from "./clientflowDeploymentHistory.mjs";

function dateLabel(value) {
  if (!value) return "–";
  const raw = String(value);
  const date = new Date(/(?:Z|[+-]\d\d:?\d\d)$/i.test(raw) ? raw : `${raw}Z`);
  return Number.isNaN(date.getTime()) ? "–" : date.toLocaleString("da-DK", { timeZone: "Europe/Copenhagen", day: "numeric", month: "long", year: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

const STEP_COLORS = {
  passed: "success.main", complete: "success.main", current: "warning.main",
  blocked: "error.main", pending: "text.disabled", unknown: "text.disabled",
};

export function ReleasePhaseList({steps, label}) {
  return <Box component="ol" aria-label={label} sx={{
    listStyle:"none", p:0, m:0, display:"grid",
    gridTemplateColumns:"repeat(auto-fit, minmax(min(100%, 112px), 1fr))", gap:1,
  }}>
    {steps.map((step, index) => <Box component="li" key={step.label}
      aria-current={step.state === "current" ? "step" : undefined}
      sx={{minWidth:0, borderTop:3, borderColor:STEP_COLORS[step.state],
        pt:0.75, overflowWrap:"anywhere"}}>
      <Typography variant="caption" display="block" fontWeight={700}>
        {index+1}. {step.label}
      </Typography>
      <Typography variant="caption" display="block" color={
        step.state === "pending" || step.state === "unknown" ? "text.secondary" : STEP_COLORS[step.state]}>
        {step.status}
      </Typography>
    </Box>)}
  </Box>;
}

export function ClientFlowActiveRollback({row}) {
  const state = rollbackStatusPresentation(row.state);
  return <Box sx={{p:{xs:1.5,sm:2},border:1,borderColor:"divider",borderRadius:2}}>
    <Stack direction="row" gap={1} alignItems="center" flexWrap="wrap">
      <Typography fontWeight={750} sx={{flex:"1 1 200px",minWidth:0,overflowWrap:"anywhere"}}>
        {row.clientName} · {row.sourceVersion} → {row.targetVersion}
      </Typography>
      <Chip size="small" color={state.color} label={state.label}
        sx={{maxWidth:"100%",height:"auto","& .MuiChip-label":{whiteSpace:"normal",py:0.5}}}/>
    </Stack>
    <Typography variant="body2" sx={{mt:1}}>
      Installationskilde (bestilling): <strong>{rollbackSourcePresentation(row.installationSource)}</strong>
    </Typography>
    <Typography variant="body2" sx={{my:1}}>{state.detail}</Typography>
    <ReleasePhaseList steps={rollbackProgress(row.state)} label="Rollbacktrin"/>
    <Typography variant="caption" color="text.secondary" display="block" sx={{mt:1.5}}>
      Status observeret: {dateLabel(new Date(row.observedAt*1000).toISOString())}
    </Typography>
    {row.approvalExpiresAt !== null && <Typography variant="caption" color="text.secondary" display="block">
      Autorisationens tidsgrænse: {dateLabel(new Date(row.approvalExpiresAt*1000).toISOString())}
    </Typography>}
    <Box component="details" sx={{mt:0.5,overflowWrap:"anywhere",color:"text.secondary",fontSize:"0.8rem"}}>
      <Box component="summary" sx={{cursor:"pointer",width:"fit-content"}}>Detaljer</Box>
      <Typography variant="caption">Rollback-ID: {row.id}</Typography>
    </Box>
  </Box>;
}

/** Pure view of canonical backend state. No network calls, timers or synthetic percentages. */
export default function ClientFlowDeploymentHistory({ rows = [], showClient = true, onCancel, busy = false, compact = false }) {
  if (!rows.length) return <Typography color="text.secondary">Ingen ClientFlow-deployments registreret.</Typography>;
  return (
    <Stack spacing={compact ? 1 : 2}>
      {rows.map((item) => {
        const state = item.queue_status === "queued" && item.state === "authorized"
          ? { ...deploymentPresentation(item.state), label: "Afventer udrulningskø" }
          : deploymentPresentation(item.state);
        const activeState = state.color === "info" ? {...state,color:"warning"} : state;
        const observedVersion = item.observed_release_id?.match(/^clientflow-(\d+\.\d+\.\d+)-seq-\d+$/)?.[1];
        if (compact && state.terminal) {
          return <Box key={item.id} sx={{ borderBottom: 1, borderColor: "divider", pb: 1 }}>
            <Stack direction="row" alignItems="center" spacing={1} useFlexGap flexWrap="wrap">
              <Typography fontWeight={750}>{showClient ? `${item.client_name || `Klient #${item.client_id}`} · ` : ""}ClientFlow {item.target_version}</Typography>
              <Chip size="small" color={state.color} label={state.label} variant="outlined" />
              <Typography variant="caption" color="text.secondary" sx={{ ml: "auto" }}>{dateLabel(item.completed_at)}</Typography>
            </Stack>
            {state.color === "error" && <Alert severity="error" sx={{ mt: 1 }}>{item.failure_message || item.failure_code || "Opdateringen fejlede."}</Alert>}
            {item.state === "rolled_back" && <Alert severity="warning" sx={{mt:1}}>{item.failure_message || item.failure_code || "Opdateringen blev tilbageført. Se rapporteret release og detaljer."}</Alert>}
            {observedVersion && <Typography variant="caption" display="block" sx={{mt:0.5}}>Rapporteret version: {observedVersion}</Typography>}
            <Box component="details" sx={{ mt: 0.5, color: "text.secondary", fontSize: "0.8rem" }}>
              <Box component="summary" sx={{ cursor: "pointer", width: "fit-content" }}>Detaljer</Box>
              <Typography variant="caption" display="block">Bestilt {dateLabel(item.requested_at)} · senest ændret {dateLabel(item.state_updated_at)}</Typography>
              <Typography variant="caption" display="block" sx={{ overflowWrap: "anywhere" }}>Deployment-ID: {item.id}{item.observed_release_id ? ` · rapporteret: ${item.observed_release_id}` : ""}</Typography>
            </Box>
          </Box>;
        }
        return (
          <Box key={item.id} sx={{ border: 1, borderColor: "divider", borderRadius: 3, p: { xs: 1.5, sm: 2.5 }, bgcolor: "action.hover" }}>
            <Stack direction="row" spacing={1.25} alignItems="flex-start" useFlexGap flexWrap="wrap">
              {item.state === "succeeded" ? <CheckCircleIcon color="success" sx={{ fontSize: 32 }} /> :
                state.color === "error" ? <ErrorIcon color="error" sx={{ fontSize: 32 }} /> :
                <PendingActionsIcon color={state.color === "warning" ? "warning" : "action"} sx={{ fontSize: 32 }} />}
              <Box sx={{ flex: "1 1 160px", minWidth: 0 }}>
                <Typography variant="h6" fontWeight={850}>ClientFlow {item.target_version}</Typography>
                <Typography variant="body2" color="text.secondary">
                  {[showClient ? item.client_name || `Klient #${item.client_id}` : null, item.target_release_id?.match(/-seq-(\d+)$/)?.[1] ? `Release ${item.target_release_id.match(/-seq-(\d+)$/)[1]}` : null].filter(Boolean).join(" · ")}
                </Typography>
              </Box>
              <Chip size="small" color={activeState.color} label={state.label} />
              {onCancel && CANCELLABLE_STATES.has(item.state) && (
                <Button size="small" color="warning" disabled={busy} onClick={() => onCancel(item)}>Annullér opdatering</Button>
              )}
            </Stack>
            <Box sx={{my:2}}>
              <ReleasePhaseList steps={deploymentProgress(item)} label="Faktiske deploymenttrin"/>
              <Typography variant="caption" display="block" color="text.secondary" sx={{mt:0.75}}>
                {DEPLOYMENT_STEPS.length} procestrin og afslutning · kun backendens registrerede tilstand. Passerede trin følger den obligatoriske tilstandsmaskine; ingen beregnet downloadprocent.
              </Typography>
            </Box>
            {state.color === "error" && <Alert severity="error" sx={{ mt: 1 }}>
              {item.failure_message || item.failure_code || "Deploymenten fejlede. Se klientens recoveryhistorik."}
            </Alert>}
            {item.state === "rolling_back" && <Alert severity="warning">Recovery pågår – start ikke en ny deployment.</Alert>}
            {item.state === "activating" && <Typography variant="body2" color="text.secondary">
              Backend har givet tilladelse til aktivering. Lokal aktivering er endnu ikke særskilt bekræftet.
            </Typography>}
            {item.state === "authorized" && <Typography variant="body2" color="text.secondary">
              {item.queue_status === "queued" ? "Bestilling registreret. Afventer udrulningskø." :
                item.queue_status === "admitted" ? "Bestilling optaget i køen. Download er endnu ikke rapporteret." :
                "Bestilling registreret. Klientens næste trin er endnu ikke rapporteret."}
            </Typography>}
            <Divider sx={{ my: 1.5 }} />
            <Stack spacing={1}>
              <Stack direction={{ xs: "column", sm: "row" }} justifyContent="space-between" gap={0.5}>
                <Typography color="text.secondary" variant="body2">{item.completed_at ? "Afsluttet" : "Bestilt"}</Typography>
                <Typography fontWeight={750} variant="body2">{dateLabel(item.completed_at || item.requested_at)}</Typography>
              </Stack>
              <Stack direction={{xs:"column",sm:"row"}} justifyContent="space-between" gap={0.5}>
                <Typography color="text.secondary" variant="body2">Seneste trinændring</Typography>
                <Typography fontWeight={750} variant="body2">{dateLabel(item.state_updated_at)}</Typography>
              </Stack>
              {item.observed_release_id && <Stack direction={{ xs: "column", sm: "row" }} justifyContent="space-between" gap={0.5}>
                <Typography color="text.secondary" variant="body2">Rapporteret version</Typography>
                <Typography fontWeight={750} variant="body2" sx={{ overflowWrap: "anywhere", minWidth: 0 }}>{observedVersion || "Ukendt"}</Typography>
              </Stack>}
            </Stack>
            <Box component="details" sx={{ mt: 1, color: "text.secondary", fontSize: "0.8rem" }}>
              <Box component="summary" sx={{ cursor: "pointer", width: "fit-content" }}>Detaljer</Box>
              <Typography variant="caption" display="block">Bestilt {dateLabel(item.requested_at)} · senest ændret {dateLabel(item.state_updated_at)}</Typography>
              <Typography variant="caption" display="block" sx={{ overflowWrap: "anywhere" }}>Deployment-ID: {item.id}{item.observed_release_id ? ` · rapporteret: ${item.observed_release_id}` : ""}</Typography>
            </Box>
          </Box>
        );
      })}
    </Stack>
  );
}


/** A single chronological read-only history, with distinct operation types. */
export function ClientFlowOperationHistory({rows}) {
  if (!rows.length) return <Typography color="text.secondary">Ingen afsluttede handlinger registreret.</Typography>;
  return <Stack spacing={1.5}>
    {rows.map(row=>row.type==="update" ? <Box key={row.key} data-operation-key={row.key}>
      <Typography variant="caption" color="text.secondary">Opdatering</Typography>
      <ClientFlowDeploymentHistory rows={[row.item]} compact />
    </Box> : <Box key={row.key} data-operation-key={row.key} sx={{borderBottom:1,borderColor:"divider",pb:1}}>
      <Typography variant="caption" color="text.secondary">Rollback</Typography>
      <Stack direction="row" spacing={1} useFlexGap flexWrap="wrap" alignItems="center">
        <Typography fontWeight={750}>{row.item.client_name || "Klient #"+row.item.client_id} · {row.sourceVersion} → {row.targetVersion}</Typography>
        <Chip size="small" variant="outlined" color={row.item.state==="succeeded"?"success":row.item.state==="failed"?"error":"default"}
          label={row.item.state==="succeeded"?"Gennemført":row.item.state==="failed"?"Rollback fejlede":"Annulleret"}/>
        <Typography variant="caption" color="text.secondary" sx={{ml:"auto"}}>{dateLabel(row.item.completed_at)}</Typography>
      </Stack>
      <Typography variant="caption" display="block" color="text.secondary">Kilde: {rollbackSourcePresentation(row.item.installation_source)}</Typography>
      {row.item.observed_release_id && <Typography variant="caption" display="block">Verificeret version: {row.item.state==="succeeded"?row.targetVersion:row.sourceVersion}</Typography>}
      <Box component="details" sx={{mt:0.5,color:"text.secondary",fontSize:"0.8rem"}}>
        <Box component="summary" sx={{cursor:"pointer",width:"fit-content"}}>Detaljer</Box>
        <Typography variant="caption" display="block" sx={{overflowWrap:"anywhere"}}>Rollback-ID: {row.item.operation_id}</Typography>
      </Box>
    </Box>)}
  </Stack>;
}
