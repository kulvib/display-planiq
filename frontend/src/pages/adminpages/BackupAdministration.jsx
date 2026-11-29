import React from "react";
import { Alert, Box, Button, Dialog, DialogActions, DialogContent, DialogTitle, Paper, Stack, TextField, Typography } from "@mui/material";
import DownloadIcon from "@mui/icons-material/Download";
import AdminRefreshButton from "../../components/AdminRefreshButton";
import client from "../../api/client";
import { getAuthSessionSignal } from "../../api/api";
import { reserveBackupDownload } from "./backupDownload.mjs";

const endpoint = "/api/superadmin/backup";
const labels = {
  authorized: "Backup godkendt. Download starter automatisk …",
  preparing: "Backup klargøres …",
  sending: "ZIP sendes til browseren …",
  response_completed: "Serveren har afsluttet overførslen. Kontrollér din downloadmappe.",
  failed: "Backup blev ikke gennemført. Prøv igen.",
  expired: "Downloadtilladelsen er udløbet. Opret en ny backup.",
};

export default function BackupAdministration() {
  const [status, setStatus] = React.useState(null);
  const [loading, setLoading] = React.useState(false);
  const [error, setError] = React.useState("");
  const [open, setOpen] = React.useState(false);
  const [password, setPassword] = React.useState("");
  const [pending, setPending] = React.useState(false);
  const [waiting, setWaiting] = React.useState(false);
  const abort = React.useRef(null);
  const attempt = React.useRef(null);
  const load = React.useCallback(async () => {
    abort.current?.abort();
    const controller = new AbortController();
    abort.current = controller;
    setLoading(true);
    try {
      const { data } = await client.get(endpoint + "/status", { signal: controller.signal });
      if (controller.signal.aborted) return;
      if (typeof data?.available !== "boolean" || typeof data?.busy !== "boolean") throw new Error("Ukendt backupstatus");
      setStatus(data);
      setError("");
      if (["response_completed", "failed", "expired"].includes(data.last_state) || !data.busy) setWaiting(false);
    } catch (e) {
      if (!controller.signal.aborted) { setStatus(null); setError(e?.message || "Kunne ikke hente backupstatus"); }
    } finally { if (!controller.signal.aborted) setLoading(false); }
  }, []);
  React.useEffect(() => {
    void load();
    return () => {
      abort.current?.abort();
      attempt.current?.controller.abort();
      attempt.current?.download.cancel();
    };
  }, [load]);
  React.useEffect(() => {
    if (!waiting && !status?.busy) return undefined;
    const timer = setInterval(() => { if (document.visibilityState !== "hidden") void load(); }, 3000);
    return () => clearInterval(timer);
  }, [waiting, status?.busy, load]);
  const authorize = async (event) => {
    event.preventDefault();
    if (!password || pending || attempt.current || !status?.available || status.busy) return;
    const session = getAuthSessionSignal();
    if (session.aborted) return;
    // Open the target synchronously in the confirmation gesture, before any
    // network await. A blocked popup must not consume a server-side grant.
    let download;
    try {
      download = reserveBackupDownload();
    } catch (e) {
      setError(e?.message || "Kunne ikke åbne downloadvinduet");
      setPassword("");
      return;
    }
    const controller = new AbortController();
    const current = { controller, download };
    attempt.current = current;
    const cancel = () => { controller.abort(); download.cancel(); };
    session.addEventListener("abort", cancel, { once: true });
    setPending(true);
    setError("");
    let issued = false;
    try {
      const { data } = await client.post(endpoint + "/ticket", { password }, { signal: controller.signal });
      issued = true;
      controller.signal.throwIfAborted();
      session.throwIfAborted();
      // Native POST to the already reserved tab. No second user action.
      download.submit(data);
      setWaiting(true);
      setStatus(old => ({ ...old, busy: true, last_state: "authorized" }));
      setOpen(false);
      void load();
    } catch (e) {
      download.cancel();
      if (!controller.signal.aborted) {
        setError(e?.message || "Kunne ikke godkende backup");
        // An issued but unused grant expires on the server. Poll its status
        // rather than automatically issuing a second authorization.
        if (issued) {
          setWaiting(true);
          void load();
        }
      }
    } finally {
      session.removeEventListener("abort", cancel);
      if (attempt.current === current) attempt.current = null;
      if (!controller.signal.aborted) {
        setPassword("");
        setPending(false);
      }
    }
  };
  return (
    <Paper elevation={0} sx={{ p: { xs: 1.5, md: 2 }, borderRadius: 2, border: "1px solid rgba(148,163,184,0.30)", bgcolor: "rgba(15,23,42,0.74)" }}>
      <Stack spacing={2}>
        <Box sx={{ display: "flex", alignItems: "flex-start", justifyContent: "space-between", gap: 2, flexWrap: "wrap" }}>
          <Typography variant="h5" sx={{ fontWeight: 900 }}>Backup og gendannelse</Typography>
          <AdminRefreshButton onClick={() => void load()} loading={loading} />
        </Box>
        <Typography color="text.secondary">Hent én ZIP med kildekode, database, de tre ordinære ClientFlow-pakker og SHA256-kontrol. En eventuel privat kvalificeringspakke medtages separat. Upload selv filen til din private Dropbox-mappe.</Typography>
        <Alert severity="warning">Filen er ukrypteret og indeholder fortrolige data. Del den ikke. Render-miljøvariabler og særskilte sikkerhedsnøgler er ikke inkluderet.</Alert>
        {error && <Alert severity="error">{error}</Alert>}
        {status?.available === false && <Alert severity="info">Backup er ikke tilgængelig i det aktive build.</Alert>}
        {status?.last_state && <Typography role="status">{labels[status.last_state] || "Ukendt status"}</Typography>}
        <Button sx={{ alignSelf: "flex-start" }} variant="contained" startIcon={<DownloadIcon />}
          disabled={!status?.available || status.busy || waiting || loading || pending} onClick={() => setOpen(true)}>
          {waiting || status?.busy ? "Backup i gang …" : "Opret komplet backup"}
        </Button>
        <Typography variant="caption" color="text.secondary">Gendannelsestest udføres separat i et isoleret miljø. Denne side ændrer ikke produktionsdatabasen.</Typography>
      </Stack>
      <Dialog open={open} onClose={pending ? undefined : () => { setOpen(false); setPassword(""); }} fullWidth maxWidth="xs">
        <Box component="form" onSubmit={authorize}>
          <DialogTitle>Bekræft backup</DialogTitle>
          <DialogContent>
            <Typography sx={{ mb: 2 }}>Genbekræft din adgangskode. Download starter automatisk efter godkendelse. Handlingen registreres i auditloggen.</Typography>
            {error && <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert>}
            <TextField autoFocus fullWidth type="password" autoComplete="current-password" label="Adgangskode" value={password}
              onChange={(event) => setPassword(event.target.value)} />
          </DialogContent>
          <DialogActions>
            <Button disabled={pending} onClick={() => { setOpen(false); setPassword(""); }}>Annuller</Button>
            <Button type="submit" variant="contained" disabled={!password || pending || waiting || status?.busy}>{pending ? "Godkender …" : "Bekræft og hent backup"}</Button>
          </DialogActions>
        </Box>
      </Dialog>
    </Paper>
  );
}
