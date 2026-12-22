import React from "react";
import {Box, Grid, Stack, TextField, Typography} from "@mui/material";
import {formatDiagnosticValue, hasDiagnosticValue, networkConnectionLabel, networkStatusLevel, operationalSystemRows} from "../../utils/controlRoomReadValues.mjs";

const BORDER = "rgba(148, 163, 184, 0.24)";
const TEXT = "#f8fafc";
const MUTED = "rgba(203, 213, 225, 0.68)";
const levelColors = {ok:"#22c55e",info:"#38bdf8",warn:"#fbbf24",error:"#f87171",neutral:MUTED};

// Actual ordinary diagnostics row, extracted without changing its layout.
export function DiagnosticStatusDot({level}) {

    const color = levelColors[level] || levelColors.neutral;
    return (
      <Box
        component="span"
        sx={{
          width: 8,
          height: 8,
          borderRadius: "50%",
          bgcolor: color,
          boxShadow: `0 0 0 4px ${color}22`,
          flex: "0 0 auto",
        }}
      />
    );
}

export function ControlRoomDiagnosticRow({row, level="neutral", CopyControl: copyControl}) {
    // The ordinary caller supplies the copy component; the machine caller
    // has no copy control. Keep the JSX binding explicit and locally scoped.
    const CopyControl = copyControl;
    const color = levelColors[level] || levelColors.neutral;
    const value = formatDiagnosticValue(row.value, row.fallback || "ukendt");

    return (
      <Grid
        key={row.label}
        size={{
          xs: 12,
          sm: row.wide ? 12 : 6
        }}>
        <Box
          sx={{
            p: 1,
            borderRadius: 2,
            background: "rgba(15,23,42,0.30)",
            border: `1px solid ${BORDER}`,
            borderLeft: `3px solid ${color}`,
            minHeight: row.unit || row.helper ? 86 : 66,
          }}
        >
          <Stack
            direction="row"
            spacing={0.75}
            sx={{
              alignItems: "flex-start",
              justifyContent: "space-between"
            }}>
            <Stack
              direction="row"
              spacing={0.7}
              sx={{
                alignItems: "center",
                minWidth: 0
              }}>
              <DiagnosticStatusDot level={level}/>
              <Typography variant="caption" sx={{ color: MUTED, fontWeight: 850, lineHeight: 1.2 }}>
                {row.label}
              </Typography>
            </Stack>
            {row.copy && CopyControl ? <CopyControl value={value} /> : null}
          </Stack>
          <Typography
            data-testid={row.proofKey ? "machine-"+row.proofKey : undefined}
            data-level={level}
            sx={{
              mt: 0.45,
              color: row.error && hasDiagnosticValue(row.value) ? "#fca5a5" : TEXT,
              fontWeight: 850,
              lineHeight: 1.22,
              overflowWrap: "anywhere",
              wordBreak: "break-word",
            }}
          >
            {value}
          </Typography>
          {row.unit || row.helper ? (
            <Typography variant="caption" sx={{ display: "block", mt: 0.45, color: MUTED, overflowWrap: "anywhere" }}>
              {row.unit ? row.unit : row.helper}{row.unit && row.helper ? ` · ${row.helper}` : ""}
            </Typography>
          ) : null}
        </Box>
      </Grid>
    );
}

// Shared ordinary Configuration input. The scoped machine consumer passes
// disabled=true and no mutation callback.
export function BrowserRefreshIntervalField({value,onChange,disabled=false,editable=false,sx,proofKey}) {
  return <TextField size="small" fullWidth type="number" label="Automatisk browser refresh (sek.)"
    value={value} onChange={onChange} disabled={disabled || !editable}
    slotProps={{htmlInput:{min:0,max:86400,step:1,...(proofKey ? {"data-testid":"machine-"+proofKey} : {})}}}
    helperText={editable ? "0 = slået fra. Ellers 60–86400 sekunder." : "Du har kun læseadgang til browser refresh"} sx={sx}/>;
}

export function NetworkConnectionHeading({client,clientOnline,proofKey}) {
  const level=networkStatusLevel(client);
  const tone=clientOnline===true ? level==="ok" ? "#22c55e" : level==="error" ? "#f87171" : "#fbbf24" : MUTED;
  return <Typography fontWeight={850} data-testid={proofKey?"machine-"+proofKey:undefined} sx={{color:tone,mb:0.75}}>
    {networkConnectionLabel(client,clientOnline)}
  </Typography>;
}


// Private values stay with the ordinary authorized caller or a separate
// local-only qualification surface. The hosted OIDC read does not use these.
export function ControlRoomInfoRow({label,value,copy=false,color,CopyControl,proofKey}) {
  return (
    <Box sx={{
      display:"grid",gridTemplateColumns:{xs:"1fr",sm:"minmax(130px, 180px) 1fr auto"},
      alignItems:"center",gap:{xs:0.5,sm:1},py:1,borderTop:`1px solid ${BORDER}`,minWidth:0,
    }}>
      <Typography variant="caption" sx={{color:MUTED,fontWeight:850,textTransform:"uppercase",letterSpacing:0.35}}>
        {label}
      </Typography>
      <Typography data-testid={proofKey?"local-control-"+proofKey:undefined}
        sx={{color:color||TEXT,fontWeight:650,minWidth:0,overflow:"hidden",textOverflow:"ellipsis"}}>
        {value||"ukendt"}
      </Typography>
      {copy&&CopyControl?<CopyControl value={value}/>:null}
    </Box>
  );
}

export function ControlRoomSystemOperationalRows({client,clientOnline,uptime,lastSeen,observe=false}) {
  return operationalSystemRows({client,clientOnline,uptime,lastSeen}).map(({proofKey,...row})=>
    <ControlRoomInfoRow key={proofKey} {...row} proofKey={observe?proofKey:undefined}/>);
}

// Shared read-only value display of the ordinary update cards. Action
// controls and permission decisions stay in their ordinary controllers.
export function ControlRoomUpdateValues({installedLabel,installed,targetLabel,target,statusColor,
  installedProofKey,targetProofKey}) {
  const hasTarget = target !== null && target !== undefined && target !== "—";
  const hasInstalled = installed !== null && installed !== undefined;
  return (
    <Box sx={{ display: "grid", gridTemplateColumns: hasInstalled && hasTarget ? "minmax(0,1fr) minmax(0,1fr)" : "minmax(0,1fr)", gap: 1 }}>
      {hasInstalled && <Box sx={{ minWidth: 0 }}>
        <Typography variant="caption" sx={{ color: MUTED }}>{installedLabel}</Typography>
        <Typography variant="h6" component="div" data-testid={installedProofKey?"local-control-"+installedProofKey:undefined}
          sx={{ fontWeight: 850, color: TEXT, overflowWrap: "anywhere" }}>{installed}</Typography>
      </Box>}
      {hasTarget && <Box sx={{ minWidth: 0 }}>
        <Typography variant="caption" sx={{ color: MUTED }}>{targetLabel}</Typography>
        <Box data-testid={targetProofKey?"local-control-"+targetProofKey:undefined}
          sx={{ minWidth: 0, color: statusColor, fontWeight: 850, fontSize: "1.25rem", overflowWrap: "anywhere" }}>{target}</Box>
      </Box>}
    </Box>
  );
}

export function ActiveNetworkFields({client,CopyControl,observe=false}) {
  const fields=[["Forbindelse","active_network_type"],["IP-adresse","active_network_ip"],
    ["Interface","active_network_interface"]];
  return fields.map(([label,key])=>{
    const value=String(client?.[key]??"").trim();
    return <ControlRoomInfoRow key={key} label={label} value={value||"ukendt"}
      copy={Boolean(value)&&label!=="Forbindelse"} CopyControl={CopyControl}
      proofKey={observe?key:undefined}/>;
  });
}

export function KioskUrlField({value,onChange,disabled=false,editable=false,sx,observe=false}) {
  return <TextField size="small" fullWidth label="Kiosk URL" value={value} onChange={onChange}
    disabled={disabled||!editable}
    helperText={editable?"Domæne uden scheme normaliseres til HTTPS. HTTP er kun tilladt til localhost eller 127.0.0.1.":"Du har kun læseadgang til kiosk URL"}
    slotProps={observe?{htmlInput:{"data-testid":"local-control-kiosk_url"}}:undefined} sx={sx}/>;
}
