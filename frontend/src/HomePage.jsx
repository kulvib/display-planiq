import React, { useState, useEffect } from "react";
import { Box, Typography, Paper, Stack, Grid, Chip, Button } from "@mui/material";
import { Link } from "react-router-dom";
import PeopleIcon from "@mui/icons-material/People";
import CalendarMonthIcon from "@mui/icons-material/CalendarMonth";
import AdminPanelSettingsIcon from "@mui/icons-material/AdminPanelSettings";
import { useAuth } from "./auth/AuthProvider";
import { getOrganizations, getControlRoomClients, getAuthSessionSignal } from "./api";
import { homeClientStatus, HOME_FLEET_REFRESH_MS, HOME_FLEET_MAX_AGE_MS } from "./utils/clientSearchSort.mjs";
import { compactDarkChipSx } from "./utils/chipStyles";
import { PRODUCT_BRAND } from "./branding";
import PlanIQBrandLockup from "./PlanIQBrandLockup";

function ActionCard({ title, description, to, icon }) {
  return (
    <Paper
      component={Link}
      to={to}
      elevation={0}
      sx={{
        textDecoration: "none",
        color: "inherit",
        cursor: "pointer",
        height: "100%",
        p: { xs: 2, md: 2.4 },
        borderRadius: 2,
        background: "rgba(15,23,42,0.62)",
        border: "1px solid rgba(148,163,184,0.16)",
        boxShadow: "inset 0 1px 0 rgba(255,255,255,0.04)",
        display: "flex",
        flexDirection: "column",
        gap: 1.25,
        transition: "background 160ms ease, border-color 160ms ease, box-shadow 160ms ease, transform 160ms ease",
        "&:hover": {
          transform: "translateY(-2px)",
          background: "linear-gradient(135deg, rgba(56,189,248,0.18), rgba(20,184,166,0.10))",
          borderColor: "rgba(56,189,248,0.34)",
          boxShadow: "0 18px 55px rgba(8,47,73,0.24), inset 0 1px 0 rgba(255,255,255,0.05)",
        },
        "&:focus-visible": {
          outline: "2px solid rgba(56,189,248,0.75)",
          outlineOffset: 3,
          transform: "translateY(-2px)",
          background: "linear-gradient(135deg, rgba(56,189,248,0.18), rgba(20,184,166,0.10))",
          borderColor: "rgba(56,189,248,0.42)",
        },
      }}
    >
      <Box
        sx={{
          width: 42,
          height: 42,
          borderRadius: 2,
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          color: "#bae6fd",
          bgcolor: "rgba(56,189,248,0.12)",
          border: "1px solid rgba(56,189,248,0.18)",
        }}
      >
        {icon}
      </Box>

      <Box sx={{ flexGrow: 1 }}>
        <Typography variant="h6" sx={{ fontWeight: 950, color: "#f8fafc", lineHeight: 1.1 }}>
          {title}
        </Typography>
        <Typography variant="body2" sx={{ mt: 0.65, color: "rgba(203,213,225,0.68)", lineHeight: 1.45 }}>
          {description}
        </Typography>
      </Box>

    </Paper>
  );
}

function HomeFleetStatus() {
  const [snapshot, setSnapshot] = useState(null);
  const [now, setNow] = useState(() => Date.now());
  const [unavailable, setUnavailable] = useState(false);
  const [page, setPage] = useState(0);
  const pageSize = 12;

  useEffect(() => {
    const session = getAuthSessionSignal();
    let disposed = false, request = null, refresh = null, expiry = null;
    const visible = () => document.visibilityState !== "hidden";
    function stop() {
      if (refresh !== null) window.clearTimeout(refresh);
      if (expiry !== null) window.clearInterval(expiry);
      refresh = expiry = null;
      request?.abort();
      request = null;
      setSnapshot(null);
    }
    const active = () => !disposed && !session.aborted && visible();
    async function load() {
      if (!active() || request) return;
      const controller = new AbortController();
      request = controller;
      try {
        const data = await getControlRoomClients({
          signal: AbortSignal.any([session, controller.signal, AbortSignal.timeout(10000)]),
        });
        if (!active() || request !== controller) return;
        if (!Array.isArray(data)) throw new Error("Klientstatus ikke verificeret");
        const rows = data.filter(client => client?.status === "approved");
        if (rows.some(client => !Number.isSafeInteger(client.id) || client.id <= 0 ||
            typeof client.name !== "string") || new Set(rows.map(client => client.id)).size !== rows.length)
          throw new Error("Ugyldig klientstatus");
        const at = Date.now();
        setNow(at);
        setSnapshot({rows,at});
        setUnavailable(false);
      } catch {
        if (!active() || request !== controller) return;
        setSnapshot(null);
        setUnavailable(true);
      } finally {
        if (request === controller) {
          request = null;
          if (active()) refresh = window.setTimeout(load, HOME_FLEET_REFRESH_MS);
        }
      }
    }
    function resume() {
      stop();
      if (!active()) return;
      setUnavailable(false);
      setNow(Date.now());
      expiry = window.setInterval(() => setNow(Date.now()), 5000);
      void load();
    }
    document.addEventListener("visibilitychange", resume);
    session.addEventListener("abort", stop, {once:true});
    resume();
    return () => {
      disposed = true;
      if (refresh !== null) window.clearTimeout(refresh);
      if (expiry !== null) window.clearInterval(expiry);
      request?.abort();
      session.removeEventListener("abort", stop);
      document.removeEventListener("visibilitychange", resume);
    };
  }, []);

  const fresh = snapshot && now >= snapshot.at && now - snapshot.at <= HOME_FLEET_MAX_AGE_MS;
  const rows = fresh ? snapshot.rows.map(client => ({client, ...homeClientStatus(client, now)})) : [];
  const online = rows.filter(row => row.presence.label === "Online").length;
  const offline = rows.filter(row => row.presence.label === "Offline").length;
  const unknown = rows.length - online - offline;
  const lastPage = Math.max(0, Math.ceil(rows.length / pageSize) - 1);
  const safePage = Math.min(page, lastPage);
  const chip = (status) => <Chip size="small" label={status.label} sx={compactDarkChipSx(status.tone)} />;
  const date = value => value == null ? "Ikke rapporteret" : new Intl.DateTimeFormat("da-DK", {
    dateStyle:"short", timeStyle:"medium", timeZone:"Europe/Copenhagen",
  }).format(value);
  return <Paper elevation={0} aria-label="System- og klientstatus"
    sx={{mt:2,p:{xs:2,sm:2.5},borderRadius:2,background:"rgba(15,23,42,0.62)",
      border:"1px solid rgba(148,163,184,0.16)"}}>
    <Stack spacing={1.5}>
      <Typography variant="h6" sx={{fontWeight:900}}>System- og klientstatus</Typography>
      <Stack direction="row" gap={1} useFlexGap flexWrap="wrap" alignItems="center">
        {chip(fresh ? {tone:"success",label:"Statusdata tilgængelige"} :
          {tone:unavailable?"warning":"neutral",label:unavailable?"Statusdata utilgængelige":"Afventer aktuelle statusdata"})}
        {fresh && <>
          {chip({tone:"success",label:online+" online"})}
          {chip({tone:"error",label:offline+" offline"})}
          {chip({tone:"neutral",label:unknown+" ukendt"})}
          <Typography variant="caption" color="text.secondary">Hentet {date(snapshot.at)}</Typography>
        </>}
      </Stack>
      {fresh && !rows.length && <Typography color="text.secondary">Ingen godkendte klienter i din adgang.</Typography>}
      {fresh && rows.slice(safePage*pageSize,(safePage+1)*pageSize).map(row =>
        <Box key={row.client.id} sx={{p:1.25,borderRadius:1.5,border:"1px solid rgba(148,163,184,0.16)"}}>
          <Stack direction={{xs:"column",sm:"row"}} gap={1} alignItems={{sm:"center"}}>
            <Box sx={{flex:"1 1 200px",minWidth:0}}>
              <Typography sx={{fontWeight:800,overflowWrap:"anywhere"}}>{row.client.name}</Typography>
              <Typography variant="caption" color="text.secondary">
                ClientFlow {row.version || "ukendt"} · Sidst rapporteret {date(row.reportedAt)}
              </Typography>
            </Box>
            <Stack direction="row" gap={.5} flexWrap="wrap" useFlexGap>
              {chip(row.presence)}{chip(row.kiosk)}{chip(row.system)}{row.health && chip(row.health)}
            </Stack>
          </Stack>
        </Box>)}
      {fresh && rows.length > pageSize && <Stack direction="row" gap={1} alignItems="center">
        <Typography variant="caption" sx={{flex:1}}>{safePage*pageSize+1}–{Math.min(rows.length,(safePage+1)*pageSize)} af {rows.length}</Typography>
        <Button size="small" disabled={safePage===0} onClick={()=>setPage(safePage-1)}>Forrige</Button>
        <Button size="small" disabled={safePage===lastPage} onClick={()=>setPage(safePage+1)}>Næste</Button>
      </Stack>}
      <Typography variant="caption" color="text.secondary">
        Statusdata viser den seneste verificerede klientkontakt og agenttilstand. Remote Desktop, Livestream,
        opdatering og rollback kræver deres egne aktuelle driftsbeviser i Control Room.
      </Typography>
      <Button component={Link} to="/clients" size="small" sx={{alignSelf:"flex-start"}}>Åbn Control Room</Button>
    </Stack>
  </Paper>;
}

export default function HomePage() {
  const { user, isAdmin, isViewer } = useAuth();
  const [organizationName, setOrganizationName] = useState("");

  useEffect(() => {
    const organizationId = user?.organization_id;

    if (user && user.role === "bruger" && organizationId) {
      getOrganizations()
        .then((organizations) => {
          const organization = organizations.find((item) => String(item.id) === String(organizationId));
          setOrganizationName(organization ? organization.name : "");
        })
        .catch(() => setOrganizationName(""));
    } else {
      setOrganizationName("");
    }
  }, [user]);

  const subtitle = !isAdmin && !isViewer && organizationName
    ? `Administration af skærme for ${organizationName}`
    : PRODUCT_BRAND.homeSubtitle;

  return (
    <Box
      sx={{
        maxWidth: 1100,
        mx: "auto",
        py: { xs: 2, md: 5 },
        px: { xs: 0.5, sm: 0 },
      }}
    >
      <Paper
        elevation={0}
        sx={{
          position: "relative",
          overflow: "hidden",
          p: { xs: 2.25, sm: 3.5, md: 5 },
          borderRadius: 2,
          background:
            "radial-gradient(circle at 12% 0%, rgba(56,189,248,0.24), transparent 32%), radial-gradient(circle at 86% 12%, rgba(34,197,94,0.14), transparent 28%), linear-gradient(135deg, rgba(15,23,42,0.92), rgba(2,6,23,0.88))",
          border: "1px solid rgba(148,163,184,0.18)",
          boxShadow: "0 28px 90px rgba(0,0,0,0.34), inset 0 1px 0 rgba(255,255,255,0.05)",
        }}
      >
        <Box
          sx={{
            position: "absolute",
            inset: "auto -15% -35% auto",
            width: 420,
            height: 420,
            borderRadius: "50%",
            background: "rgba(56,189,248,0.09)",
            filter: "blur(24px)",
            pointerEvents: "none",
          }}
        />

        <Stack spacing={2.2} sx={{ position: "relative" }}>
          <PlanIQBrandLockup size="home" showSubtitle />

          <Box>
            <Typography
              variant="h4"
              sx={{
                fontWeight: 950,
                color: "#f8fafc",
                lineHeight: 1.02,
                fontSize: { xs: "2rem", sm: "2.6rem", md: "3.35rem" },
                maxWidth: 760,
              }}
            >
              {PRODUCT_BRAND.productAreaName}
            </Typography>
            <Typography
              variant="h6"
              sx={{
                mt: 1.2,
                color: "rgba(203,213,225,0.72)",
                fontWeight: 650,
                lineHeight: 1.4,
                maxWidth: 720,
              }}
            >
              {subtitle}
            </Typography>
          </Box>

          <Grid container spacing={1.5} sx={{ pt: 1 }}>
            <Grid
              size={{
                xs: 12,
                md: isAdmin || isViewer ? 4 : 6
              }}>
              <ActionCard
                title="Klienter"
                description="Se skærme og status."
                to="/clients"
                icon={<PeopleIcon />}
              />
            </Grid>
            <Grid
              size={{
                xs: 12,
                md: isAdmin || isViewer ? 4 : 6
              }}>
              <ActionCard
                title="Kalender"
                description="Planlæg tænd/sluk-dage og få overblik over driftstider."
                to="/calendar"
                icon={<CalendarMonthIcon />}
              />
            </Grid>
            {(isAdmin || isViewer) && (
              <Grid
                size={{
                  xs: 12,
                  md: 4
                }}>
                <ActionCard
                  title="Administration"
                  description="Administrér brugere, organisationer og systemopsætning."
                  to="/administration"
                  icon={<AdminPanelSettingsIcon />}
                />
              </Grid>
            )}
          </Grid>
        </Stack>
      </Paper>
      {user && <HomeFleetStatus key={JSON.stringify([user.id,user.role,user.organization_id])} />}
    </Box>
  );
}
