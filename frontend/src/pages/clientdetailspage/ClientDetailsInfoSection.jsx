import React from "react";
import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  Chip,
  CircularProgress,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  Divider,
  Grid,
  FormControlLabel,
  Checkbox,
  IconButton,
  MenuItem,
  Stack,
  Switch,
  Tab,
  Tabs,
  TextField,
  Tooltip,
  Typography,
  useMediaQuery,
} from "@mui/material";
import { useTheme } from "@mui/material/styles";
import ContentCopyIcon from "@mui/icons-material/ContentCopy";
import OpenInNewIcon from "@mui/icons-material/OpenInNew";
import SaveIcon from "@mui/icons-material/Save";
import SystemUpdateAltIcon from "@mui/icons-material/SystemUpdateAlt";
import DeleteSweepIcon from "@mui/icons-material/DeleteSweep";
import RefreshIcon from "@mui/icons-material/Refresh";
import { buildClientflowUpdateRequest } from "./clientflowUpdateRequest.mjs";
import { editConfigurationDraft, reconcileConfigurationDraft } from "./configurationDraft.mjs";
import apiClient from "../../api/client";
import { BASELINE_ID, BASELINE_VERSION, validateManagedPreview, validateOrderAvailability, verifyOrderResult } from "../adminpages/clientflowStandardOrders.mjs";
import { normalizeClientflowReleaseCatalog, selectableClientflowUpdateReleases, compatibleClientflowUpdateReleases, managedUpdateNotice } from "./clientflowCatalogOptions.mjs";
import { getOrganizations as apiGetOrganizations, updateClient as apiUpdateClient, changeClientOrganization as apiChangeClientOrganization, getClientflowReleases, getActiveClientflowDeployment, getClientflowRecoveryGate, acknowledgeClientflowRecovery, requestClientflowDeployment, cancelClientflowDeployment, requestOsUpdate, requestFirmwareUpdate, requestCfadminPasswordChange as apiRequestCfadminPasswordChange, requestLocalHostnameChange as apiRequestLocalHostnameChange, getClientLocalManagement as apiGetClientLocalManagement } from "../../api";
import { useAuth } from "../../auth/AuthProvider";
import { compactDarkChipSx } from "../../utils/chipStyles";
import DateTimeEditDialog from "../calendarpage/DateTimeEditDialog";
import { summarizeServiceLevels } from "../../utils/serviceHealthSummary.mjs";
import { ubuntuInventoryView, ubuntuInstallAllowed, firmwareInventoryView, diagnosticServiceLevel, defaultClientflowTarget, livestreamDiagnosticsView } from "../../utils/controlRoomPresentation.mjs";
import { calendarRebootView } from "./calendarRebootStatus.mjs";
import ClientFlowHistoryOnDemand from "./ClientFlowHistoryOnDemand";

const UKEDAGE = ["Søndag", "Mandag", "Tirsdag", "Onsdag", "Torsdag", "Fredag", "Lørdag"];

const FIELD_BG = "rgba(15, 23, 42, 0.48)";
const BORDER = "rgba(148, 163, 184, 0.24)";
const TEXT = "#f8fafc";
const MUTED = "rgba(203, 213, 225, 0.68)";


const CLIENTFLOW_DEPLOYMENT_STEPS = [
  { key: "authorized", label: "Autoriseret", description: "Backend har bundet deploymenten til en konkret godkendt release.", progress: 10 },
  { key: "downloading", label: "Downloader", description: "Den stabile updater downloader præcis den autoriserede bundle.", progress: 25 },
  { key: "verified", label: "Verificeret", description: "Bundle SHA-256, størrelse og provenance er verificeret.", progress: 42 },
  { key: "staged", label: "Staged", description: "Releasen er staged lokalt og backend har registreret det.", progress: 58 },
  { key: "activating", label: "Aktiverer", description: "Backendens activation-gate er passeret, og den lokale release aktiveres.", progress: 75 },
  { key: "health_check", label: "Health check", description: "Den nye release kontrolleres efter aktivering.", progress: 90 },
];

const CLIENTFLOW_DEPLOYMENT_ACTIVE_STATES = new Set([
  "authorized", "downloading", "verified", "staged", "activating", "health_check", "rolling_back",
]);
const CLIENTFLOW_DEPLOYMENT_TERMINAL_STATES = new Set([
  "succeeded", "failed", "cancelled", "rolled_back", "recovery_failed",
]);
const CLIENTFLOW_DEPLOYMENT_CANCELLABLE_STATES = new Set([
  "authorized", "downloading", "verified", "staged",
]);
const UPDATE_DETAIL_FINISHED_FEEDBACK_MS = 5_000;
const CLIENTFLOW_FINISHED_FEEDBACK_MS = UPDATE_DETAIL_FINISHED_FEEDBACK_MS;

function compareClientflowVersions(left, right) {
  const parse = (value) => String(value || "").replace(/^v/i, "").split(".").map((part) => Number.parseInt(part, 10) || 0);
  const a = parse(left);
  const b = parse(right);
  const width = Math.max(a.length, b.length);
  for (let index = 0; index < width; index += 1) {
    const delta = (a[index] || 0) - (b[index] || 0);
    if (delta !== 0) return delta > 0 ? 1 : -1;
  }
  return 0;
}

const UBUNTU_UPDATE_STEPS = [
  { key: "requested", label: "Afventer klient", description: "Backend har registreret Ubuntu-opdateringen. Klienten henter den ved næste sync.", progress: 12 },
  { key: "starting", label: "Starter", description: "Klienten har modtaget Ubuntu-opdateringen og starter update-flowet.", progress: 24 },
  { key: "checking", label: "Henter pakkeliste", description: "Klienten opdaterer pakkelisten og tjekker Ubuntu-repositories.", progress: 42 },
  { key: "installing", label: "Installerer pakker", description: "Klienten installerer Ubuntu-opdateringer.", progress: 72 },
  { key: "cleanup", label: "Rydder op", description: "Klienten rydder op efter opdateringen.", progress: 88 },
  { key: "rebooting", label: "Genstarter", description: "Klienten genstarter, hvis Ubuntu kræver det.", progress: 96 },
];

const UBUNTU_UPDATE_BUSY_STEPS = new Set(UBUNTU_UPDATE_STEPS.map((step) => step.key));
const UBUNTU_FINISHED_FEEDBACK_MS = UPDATE_DETAIL_FINISHED_FEEDBACK_MS;
const UBUNTU_REQUEST_WAIT_TIMEOUT_MS = 120_000;

function normalizeClientflowDeploymentState(value) {
  return String(value || "").trim().toLowerCase();
}

function getClientflowDeploymentStepMeta(state) {
  const normalized = normalizeClientflowDeploymentState(state);
  const index = CLIENTFLOW_DEPLOYMENT_STEPS.findIndex((step) => step.key === normalized);
  if (index >= 0) return { ...CLIENTFLOW_DEPLOYMENT_STEPS[index], index };
  if (normalized === "succeeded") {
    return { label: "Gennemført", description: "ClientFlow-deploymenten er aktiveret og health-checket.", index: CLIENTFLOW_DEPLOYMENT_STEPS.length, progress: 100 };
  }
  if (normalized === "rolling_back") {
    return { label: "Ruller tilbage", description: "Aktiveringen fejlede, og den tidligere release gendannes.", index: -1, progress: 100 };
  }
  if (normalized === "rolled_back") {
    return { label: "Rullet tilbage", description: "Den tidligere release er gendannet efter en fejlet aktivering.", index: -1, progress: 100 };
  }
  if (normalized === "cancelled") {
    return { label: "Annulleret", description: "Deploymenten blev annulleret før aktivering.", index: -1, progress: 0 };
  }
  if (normalized === "recovery_failed") {
    return { label: "Recovery fejlede", description: "Aktivering og recovery kunne ikke afsluttes sikkert.", index: -1, progress: 100 };
  }
  if (normalized === "failed") {
    return { label: "Fejl", description: "ClientFlow-deploymenten fejlede.", index: -1, progress: 100 };
  }
  return { label: "Klar", description: "Ingen aktiv ClientFlow-deployment.", index: -1, progress: 0 };
}

function formatUpdateDateTime(value) {
  if (!value) return null;
  const raw = String(value);
  const d = new Date(raw.endsWith("Z") || /[+-]\d{2}:?\d{2}$/.test(raw) ? raw : `${raw}Z`);
  if (Number.isNaN(d.getTime())) return null;
  return new Intl.DateTimeFormat("da-DK", {
    timeZone: "Europe/Copenhagen",
    day: "2-digit",
    month: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  }).format(d);
}

function UpdateStepTimeline({ steps, currentIndex = -1, terminal = false, error = false }) {
  if (!Array.isArray(steps) || steps.length === 0) return null;
  return (
    <Stack
      direction="row"
      spacing={0.75}
      useFlexGap
      sx={{
        flexWrap: "wrap",
        mt: 1
      }}>
      {steps.map((step, index) => {
        const done = !error && (terminal || (currentIndex >= 0 && index < currentIndex));
        const active = !terminal && !error && index === currentIndex;
        const chipTone = error && index === currentIndex
          ? "error"
          : active
          ? "info"
          : done
          ? "success"
          : "neutral";
        return (
          <Chip
            key={step.key}
            size="small"
            label={`${index + 1}. ${step.label}`}
            sx={compactDarkChipSx(chipTone, {
              height: 22,
              fontWeight: active ? 900 : 750,
              "& .MuiChip-label": { px: 0.9, fontSize: "0.68rem" },
            })}
          />
        );
      })}
    </Stack>
  );
}

// Shared visual contract for all three update mechanisms. Data, permission
// and actual command states remain owned by their respective controllers.
function UpdateSummary({ title, installedLabel, installed, targetLabel, target, status, statusColor, action, helper }) {
  return (
    <Stack spacing={1.2}>
      <Typography variant="subtitle2" sx={{ color: TEXT, fontWeight: 950 }}>{title}</Typography>
      <Box sx={{ display: "grid", gridTemplateColumns: "minmax(0,1fr) minmax(0,1fr)", gap: 1.25 }}>
        <Box sx={{ minWidth: 0 }}>
          <Typography variant="caption" sx={{ color: MUTED }}>{installedLabel}</Typography>
          <Typography variant="h6" component="div" sx={{ fontWeight: 850, color: TEXT, overflowWrap: "anywhere" }}>{installed}</Typography>
        </Box>
        <Box sx={{ minWidth: 0 }}>
          <Typography variant="caption" sx={{ color: MUTED }}>{targetLabel}</Typography>
          <Box sx={{ minWidth: 0, color: statusColor, fontWeight: 850, fontSize: "1.25rem", overflowWrap: "anywhere" }}>{target}</Box>
        </Box>
      </Box>
      <Stack direction="row" alignItems="center" spacing={0.75} role="status">
        <Box aria-hidden="true" sx={{ width: 8, height: 8, flexShrink: 0, borderRadius: "50%", bgcolor: statusColor }} />
        <Typography variant="body2" sx={{ color: statusColor, fontWeight: 750, overflowWrap: "anywhere" }}>{status}</Typography>
      </Stack>
      {helper && <Typography variant="caption" sx={{ color: MUTED }}>{helper}</Typography>}
      {action && <Stack spacing={0.75}>{action}</Stack>}
    </Stack>
  );
}

function ClientFlowUpdateControl({ clientId, clientVersion, clientOnline, pendingOsUpdate, pendingFirmwareUpdate, showSnackbar, onFinished, deployment, onDeploymentChange }) {
  const { user } = useAuth();
  const isSuperadmin = user?.role === "superadmin";
  const [standardIntent, setStandardIntent] = React.useState(null);
  const [standardPassword, setStandardPassword] = React.useState("");
  const [managedPreview, setManagedPreview] = React.useState(null);
  const [managedPreviewState, setManagedPreviewState] = React.useState({ phase: "idle" });
  const standardRequest = React.useRef(null);
  const standardMounted = React.useRef(false);
  React.useEffect(() => {
    standardMounted.current = true;
    return () => { standardMounted.current = false; standardRequest.current?.abort(); };
  }, []);
  const [polling, setPolling] = React.useState(false);
  const [starting, setStarting] = React.useState(false);
  const [cancelling, setCancelling] = React.useState(false);
  const [feedbackVisible, setFeedbackVisible] = React.useState(false);
  const [releaseCatalog, setReleaseCatalog] = React.useState(null);
  const [catalogLoading, setCatalogLoading] = React.useState(false);
  const [catalogError, setCatalogError] = React.useState("");
  const [catalogRetryKey, setCatalogRetryKey] = React.useState(0);
  const [selectedVersion, setSelectedVersion] = React.useState("auto");
  const [updateReasonDialogOpen, setUpdateReasonDialogOpen] = React.useState(false);
  const [updateReason, setUpdateReason] = React.useState("");
  const [recoveryGate, setRecoveryGate] = React.useState(null);
  const [recoveryGateLoading, setRecoveryGateLoading] = React.useState(true);
  const [recoveryGateError, setRecoveryGateError] = React.useState("");
  const [recoveryDialogOpen, setRecoveryDialogOpen] = React.useState(false);
  const [recoveryConfirmed, setRecoveryConfirmed] = React.useState(false);
  const [recoveryReason, setRecoveryReason] = React.useState("");
  const [recoverySaving, setRecoverySaving] = React.useState(false);
  const [recoveryRefreshKey, setRecoveryRefreshKey] = React.useState(0);
  const state = normalizeClientflowDeploymentState(deployment?.state);
  const meta = deployment?.queue_status === "queued" && state === "authorized"
    ? { ...getClientflowDeploymentStepMeta(state), label: "Afventer udrulningskø", description: "Opdateringen er bestilt og afventer en ledig plads." }
    : getClientflowDeploymentStepMeta(state);
  const inProgress = CLIENTFLOW_DEPLOYMENT_ACTIVE_STATES.has(state);
  const finished = CLIENTFLOW_DEPLOYMENT_TERMINAL_STATES.has(state);
  const otherUpdateInProgress = !inProgress && (pendingOsUpdate === true || pendingFirmwareUpdate === true);
  const installedVersion = clientVersion;
  const latestVersion = releaseCatalog?.latest_stable || null;
  const catalogUpdateReleases = React.useMemo(
    () => selectableClientflowUpdateReleases(releaseCatalog),
    [releaseCatalog],
  );
  const selectableReleases = React.useMemo(
    () => compatibleClientflowUpdateReleases(releaseCatalog, installedVersion),
    [releaseCatalog, installedVersion],
  );
  const requestedVersion = selectedVersion === "auto" ? defaultClientflowTarget(installedVersion, latestVersion, selectableReleases) : selectedVersion;
  const resolvedSelectedVersion = selectableReleases.some((release) => release.version === requestedVersion) ? requestedVersion : "";
  React.useEffect(() => { setSelectedVersion("auto"); }, [installedVersion]);
  const selectedRelease = selectableReleases.find((release) => release.version === resolvedSelectedVersion) || null;
  const standardBaseline = releaseCatalog?.catalog_sequence >= 1250;
  const legacyStandardEligible = standardBaseline && releaseCatalog?.catalog_sequence === 1250 &&
    latestVersion === BASELINE_VERSION && resolvedSelectedVersion === BASELINE_VERSION &&
    selectedRelease?.release_id === BASELINE_ID && selectedRelease?.rollback_allowed === false &&
    String(installedVersion || "").replace(/^v/i, "") === "1.3.47" &&
    Number.isSafeInteger(Number(clientId)) && Number(clientId) > 0 && isSuperadmin && clientOnline === true;
  const managedEligible = Boolean(standardBaseline && isSuperadmin && clientOnline === true &&
    managedPreview?.client_id === Number(clientId) && managedPreview.source_version === String(installedVersion || "").replace(/^v/i, ""));
  const standardEligible = legacyStandardEligible || managedEligible;
  React.useEffect(() => {
    setManagedPreview(null);
    setManagedPreviewState({ phase: "idle" });
    if (!standardBaseline || !isSuperadmin || !clientId || !clientOnline || inProgress || !installedVersion) return undefined;
    const controller = new AbortController();
    setManagedPreviewState({ phase: "loading" });
    apiClient.get("/api/clientflow/standard-deployments/managed/clients/" + Number(clientId) + "/preview", { signal: controller.signal })
      .then(({data}) => {
        if (controller.signal.aborted) return;
        const preview = validateManagedPreview(data, Number(clientId), installedVersion);
        setManagedPreview(preview);
        setManagedPreviewState(preview ? { phase: "ready" } : { phase: "denied", code: data.reason_code });
      }).catch(() => {
        if (!controller.signal.aborted) {
          setManagedPreview(null);
          setManagedPreviewState({ phase: "error" });
        }
      });
    return () => controller.abort();
  }, [standardBaseline, isSuperadmin, clientId, clientOnline, installedVersion, inProgress, catalogRetryKey, recoveryRefreshKey]);
  const selectedReleaseRequiresReboot = managedEligible ? managedPreview.requires_reboot === true : selectedRelease?.requires_reboot === true;
  const deploymentRelease = catalogUpdateReleases.find((release) => release.version === deployment?.target_version) || null;
  const deploymentRequiresReboot = deployment?.requires_reboot === true || deploymentRelease?.requires_reboot === true;
  const isDowngrade = Boolean(
    installedVersion && resolvedSelectedVersion && compareClientflowVersions(resolvedSelectedVersion, installedVersion) < 0
  );
  const sameVersionSelected = Boolean(
    installedVersion && resolvedSelectedVersion && compareClientflowVersions(resolvedSelectedVersion, installedVersion) === 0
  );
  const requestedAt = formatUpdateDateTime(deployment?.requested_at);
  const updatedAt = formatUpdateDateTime(deployment?.state_updated_at);
  const finishedAt = formatUpdateDateTime(deployment?.completed_at);
  const error = deployment?.failure_message || deployment?.failure_code || null;
  const showPanel = Boolean(deployment) && (inProgress || feedbackVisible);
  const canCancel = CLIENTFLOW_DEPLOYMENT_CANCELLABLE_STATES.has(state);

  // The update selector is deliberately fail-closed: it must receive an
  // authenticated, current catalog before it offers any deployment target.
  // Ignore late responses when switching clients, retrying or unmounting.
  React.useEffect(() => {
    let cancelled = false;
    setReleaseCatalog(null);
    setSelectedVersion("auto");
    setCatalogError("");
    setCatalogLoading(Boolean(clientId));

    if (!clientId) return () => { cancelled = true; };

    const fetchCatalog = async () => {
      try {
        const catalog = normalizeClientflowReleaseCatalog(await getClientflowReleases());
        if (!cancelled) setReleaseCatalog(catalog);
      } catch (err) {
        if (!cancelled) {
          setReleaseCatalog(null);
          setCatalogError(err?.message || "Ugyldigt svar fra ClientFlow-versionskataloget");
        }
      } finally {
        if (!cancelled) setCatalogLoading(false);
      }
    };
    void fetchCatalog();
    return () => { cancelled = true; };
  }, [clientId, catalogRetryKey]);

  React.useEffect(() => {
    let cancelled = false;
    setRecoveryGate(null);
    setRecoveryGateLoading(Boolean(clientId));
    setRecoveryGateError("");
    if (!clientId) return () => { cancelled = true; };
    getClientflowRecoveryGate(clientId)
      .then((gate) => { if (!cancelled) setRecoveryGate(gate); })
      .catch((err) => {
        if (!cancelled) setRecoveryGateError(err?.message || "Recovery-kontrol kunne ikke indlæses");
      })
      .finally(() => { if (!cancelled) setRecoveryGateLoading(false); });
    return () => { cancelled = true; };
  }, [clientId, deployment?.state, recoveryRefreshKey]);

  const confirmLocalRecovery = async () => {
    const reason = recoveryReason.trim();
    if (!recoveryGate?.deployment_id || !installedVersion || !recoveryConfirmed || reason.length < 12) return;
    setRecoverySaving(true);
    try {
      await acknowledgeClientflowRecovery(recoveryGate.deployment_id, {
        restoredVersion: installedVersion,
        reason,
      });
      setRecoveryDialogOpen(false);
      setRecoveryConfirmed(false);
      setRecoveryReason("");
      setRecoveryRefreshKey((v) => v + 1);
      showSnackbar?.({ message: "Lokal ClientFlow-recovery er registreret og auditeret", severity: "success" });
    } catch (err) {
      showSnackbar?.({ message: `Recovery-kvittering fejlede: ${err?.message || "Ukendt fejl"}`, severity: "error" });
    } finally {
      setRecoverySaving(false);
    }
  };

  React.useEffect(() => {
    const latestState = normalizeClientflowDeploymentState(deployment?.state);
    if (CLIENTFLOW_DEPLOYMENT_ACTIVE_STATES.has(latestState)) {
      setFeedbackVisible(true);
      setPolling(true);
      return;
    }
    if (polling && CLIENTFLOW_DEPLOYMENT_TERMINAL_STATES.has(latestState)) {
      setFeedbackVisible(true);
      setPolling(false);
      onFinished?.();
    }
  }, [deployment?.state, polling, onFinished]);

  React.useEffect(() => {
    if (!feedbackVisible || inProgress || starting || cancelling || !finished) return undefined;
    const timer = window.setTimeout(() => setFeedbackVisible(false), CLIENTFLOW_FINISHED_FEEDBACK_MS);
    return () => window.clearTimeout(timer);
  }, [feedbackVisible, inProgress, starting, cancelling, finished, state]);

  const executeClientFlowUpdate = async ({ confirmDowngrade = false, reason = null } = {}) => {
    if (standardBaseline || !clientId || starting || inProgress || otherUpdateInProgress || sameVersionSelected) return;
    setFeedbackVisible(true);
    setStarting(true);
    try {
      const options = buildClientflowUpdateRequest({
        targetVersion: resolvedSelectedVersion,
        sourceVersion: installedVersion,
        confirmDowngrade,
        reason,
      });
      const created = await requestClientflowDeployment(clientId, options);
      onDeploymentChange?.(created || null);
      setPolling(CLIENTFLOW_DEPLOYMENT_ACTIVE_STATES.has(normalizeClientflowDeploymentState(created?.state)));
      showSnackbar?.({ message: `ClientFlow-deployment til v${created?.target_version || resolvedSelectedVersion} er autoriseret`, severity: "success" });
    } catch (err) {
      showSnackbar?.({ message: `Fejl: ${err?.message || "Kunne ikke oprette ClientFlow-deployment"}`, severity: "error" });
    } finally {
      setStarting(false);
    }
  };

  const cancelDeployment = async () => {
    if (!deployment?.id || !canCancel || cancelling) return;
    setCancelling(true);
    try {
      const cancelled = await cancelClientflowDeployment(deployment.id);
      onDeploymentChange?.(cancelled || null);
      setPolling(false);
      setFeedbackVisible(true);
      showSnackbar?.({ message: "ClientFlow-deployment annulleret", severity: "info" });
      onFinished?.();
    } catch (err) {
      showSnackbar?.({ message: `Fejl: ${err?.message || "Kunne ikke annullere ClientFlow-deployment"}`, severity: "error" });
    } finally {
      setCancelling(false);
    }
  };

  // Standard orders share the exact same backend authorization path as
  // Administration. Review is an explicit action, never a polling loop.
  const reviewStandardUpdate = async () => {
    if (disabled || !standardEligible || standardRequest.current) return;
    const controller = new AbortController();
    standardRequest.current = controller;
    setStarting(true);
    setStandardPassword("");
    try {
      const policy = managedEligible ? managedPreview : null;
      const path = "/api/clientflow/standard-deployments" + (policy ? "/managed" : "");
      const { data } = await apiClient.get(path + "/availability", { signal: controller.signal });
      const authority = validateOrderAvailability(data, policy);
      if (!standardMounted.current || controller.signal.aborted) return;
      setStandardIntent({ authority, clientId: Number(clientId), sourceVersion: policy?.source_version ?? "1.3.47",
        organizationId: policy?.organization_id, managed: Boolean(policy), path });
    } catch (err) {
      if (standardMounted.current && !controller.signal.aborted) showSnackbar?.({ message: err?.message || "Releaseautorisation kunne ikke kontrolleres", severity: "error" });
    } finally {
      if (standardRequest.current === controller) standardRequest.current = null;
      if (standardMounted.current) setStarting(false);
    }
  };

  const closeStandardUpdate = () => {
    if (starting) return;
    setStandardIntent(null);
    setStandardPassword("");
  };

  const confirmStandardUpdate = async () => {
    if (disabled || !standardEligible || !standardIntent || !standardPassword || standardRequest.current ||
        standardIntent.clientId !== Number(clientId)) return;
    if (standardIntent.managed && (!managedEligible || managedPreview.revision !== standardIntent.authority.revision ||
        managedPreview.target_release_id !== standardIntent.authority.target_release_id ||
        managedPreview.organization_id !== standardIntent.organizationId || managedPreview.source_version !== standardIntent.sourceVersion)) {
      closeStandardUpdate();
      showSnackbar?.({ message: "Klientens releasepolitik eller organisation er ændret", severity: "error" });
      return;
    }
    const controller = new AbortController();
    standardRequest.current = controller;
    const targets = [{ client_id: standardIntent.clientId, expected_source_version: standardIntent.sourceVersion }];
    const body = { target_release_id: standardIntent.authority.target_release_id, expected_bundle_sha256: standardIntent.authority.bundle_sha256,
      expected_revision: standardIntent.authority.revision, targets, confirmed: true, password: standardPassword };
    if (standardIntent.managed) {
      targets[0].expected_organization_id = standardIntent.organizationId;
      body.organization_scope = {kind: standardIntent.organizationId === null ? "unassigned" : "organization", organization_id: standardIntent.organizationId};
    }
    setStandardPassword("");
    setStarting(true);
    try {
      const { data } = await apiClient.post(standardIntent.path, body, { signal: controller.signal });
      verifyOrderResult(data, targets, standardIntent.authority.target_release_id);
      if (!standardMounted.current || controller.signal.aborted) return;
      showSnackbar?.({ message: "ClientFlow " + standardIntent.authority.target_version + "-opdatering er bestilt", severity: "success" });
      // Read the real deployment state; do not synthesize a deployment or
      // guess download progress from the authorization response.
      try {
        const observed = await getActiveClientflowDeployment(clientId);
        if (standardMounted.current && !controller.signal.aborted && observed?.id === data.deployments[0].deployment_id) {
          onDeploymentChange?.(observed);
          setFeedbackVisible(true);
        }
      } catch {
        // The order has succeeded. Reconcile status through the existing
        // Control Room refresh instead of resubmitting an uncertain request.
      }
    } catch (err) {
      if (standardMounted.current && !controller.signal.aborted) showSnackbar?.({ message: (err?.message || "Bestillingens resultat er ukendt") + " Hent status før et nyt forsøg.", severity: "error" });
    } finally {
      body.password = "";
      if (standardRequest.current === controller) standardRequest.current = null;
      if (standardMounted.current) {
        setStarting(false);
        setStandardIntent(null);
        onFinished?.();
      }
    }
  };

  const startClientFlowUpdate = (event) => {
    event?.preventDefault?.();
    event?.stopPropagation?.();
    if (disabled) return;
    if (standardBaseline) { void reviewStandardUpdate(); return; }
    // Keep an explicit confirmation; ordinary updates generate audit text.
    setUpdateReason("");
    setUpdateReasonDialogOpen(true);
  };

  const confirmClientFlowUpdate = async () => {
    const reason = updateReason.trim();
    if ((isDowngrade && !reason) || reason.length > 500) return;
    setUpdateReasonDialogOpen(false);
    setUpdateReason("");
    await executeClientFlowUpdate({ confirmDowngrade: isDowngrade, reason });
  };

  const disabled = !clientId || starting || inProgress || otherUpdateInProgress || !releaseCatalog || (!managedEligible && (!selectedRelease || sameVersionSelected)) || recoveryGateLoading || !!recoveryGateError || recoveryGate?.blocked !== false || (standardBaseline && !standardEligible);
  const stateIsError = state === "failed" || state === "recovery_failed";
  const stateIsWarning = state === "cancelled" || state === "rolled_back" || state === "rolling_back";
  const stateIsSuccess = state === "succeeded";
  const managedNotice = managedUpdateNotice({ standardBaseline, legacyStandardEligible, managedEligible,
    isSuperadmin, clientOnline, installedVersion, inProgress, previewState: managedPreviewState });
  const statusColor = inProgress ? "#38bdf8" : otherUpdateInProgress ? "#fbbf24" : managedEligible && !disabled ? "#22c55e" : stateIsError && showPanel ? "#f87171" : stateIsSuccess && showPanel ? "#22c55e" : stateIsWarning && showPanel ? "#fbbf24" : MUTED;
  const statusText = starting ? "Autoriserer deployment" : inProgress ? meta.label : otherUpdateInProgress ? "Afventer anden opdatering" : recoveryGate?.blocked ? "Recovery kræver kontrol" : managedEligible && !disabled ? "Opdatering tilgængelig" : managedEligible ? "Afventer sikkerhedskontrol" : showPanel && deployment ? meta.label : managedNotice?.text || (releaseCatalog && selectableReleases.length === 0 ? "Ingen kompatibel opdatering" : "Klar");
  const targetVersionLabel = inProgress && deployment?.target_version ? deployment.target_version : managedEligible ? managedPreview.target_version : resolvedSelectedVersion;

  return (
    <Box sx={{ p: 1.15, borderRadius: 2, background: FIELD_BG, border: `1px solid ${BORDER}` }}>
      <UpdateSummary
        title="ClientFlow-opdatering"
        installedLabel="Installeret version"
        installed={installedVersion ? String(installedVersion).replace(/^v/i, "") : "Ukendt"}
        targetLabel="Målversion"
        target={managedEligible || inProgress ? (targetVersionLabel || "Afventer") : standardBaseline && !legacyStandardEligible ? "—" : (
          <TextField select size="small" fullWidth aria-label="Målversion" value={resolvedSelectedVersion || ""} onChange={(event) => setSelectedVersion(event.target.value)} disabled={starting || inProgress || otherUpdateInProgress || catalogLoading || !releaseCatalog || selectableReleases.length === 0} slotProps={{ select: { displayEmpty: true } }}>
            <MenuItem value="">{catalogLoading ? "Henter versioner…" : !releaseCatalog ? "Versioner ikke tilgængelige" : selectableReleases.length === 0 ? "Ingen kompatible versioner" : "Vælg målversion"}</MenuItem>
            {latestVersion && selectableReleases.some((release) => release.version === latestVersion) && <MenuItem value={latestVersion}>Seneste stabile (v{latestVersion})</MenuItem>}
            {selectableReleases.filter((release) => release.version !== latestVersion).map((release) => (
              <MenuItem key={release.version} value={release.version}>v{release.version} · {release.status === "supported" ? "understøttet" : release.status}</MenuItem>
            ))}
          </TextField>
        )}
        status={statusText}
        statusColor={statusColor}
        helper={latestVersion ? `Stabil standard: v${String(latestVersion).replace(/^v/i, "")}` : null}
        action={<>
          {canCancel && <Button fullWidth size="small" variant="outlined" color="warning" disabled={cancelling} onClick={cancelDeployment}>{cancelling ? "Annullerer…" : "Annuller deployment"}</Button>}
          <Button fullWidth size="medium" variant="contained" color={isDowngrade ? "warning" : "primary"} startIcon={starting || inProgress ? <CircularProgress size={16} color="inherit" /> : <SystemUpdateAltIcon />} disabled={disabled} type="button" onClick={startClientFlowUpdate} sx={{ borderRadius: 2, fontWeight: 850 }}>
            {starting || inProgress ? "Opdaterer ClientFlow…" : managedEligible ? "Opdater ClientFlow" : sameVersionSelected ? "Versionen er installeret" : isDowngrade ? `Nedgrader til v${resolvedSelectedVersion}` : "Opdater ClientFlow"}
          </Button>
        </>}
      />
      {recoveryGateLoading && <Typography variant="caption" sx={{ color: MUTED, mt: 1 }}>Kontrollerer tidligere recovery-fejl…</Typography>}
      {recoveryGateError && (
        <Alert severity="warning" sx={{ mt: 1 }} action={
          <Button color="inherit" size="small" onClick={() => setRecoveryRefreshKey((v) => v + 1)}>Prøv igen</Button>
        }>ClientFlow-opdatering blokeret: {recoveryGateError}</Alert>
      )}
      {recoveryGate?.blocked && (
        <Alert severity="error" sx={{ mt: 1 }} action={
          <Button
            color="inherit" size="small" disabled={inProgress || recoverySaving || !installedVersion}
            onClick={() => setRecoveryDialogOpen(true)}
          >Kvittér verificeret recovery</Button>
        }>
          Tidligere opdatering til v{recoveryGate.failed_target_version} fejlede også under recovery.
          Nye ClientFlow-opdateringer er låst, indtil den lokale transaktion, normal drift
          og systemd er kontrolleret og kvitteret af superadministrator. Aktive deployments skal annulleres først.
        </Alert>
      )}
      <Dialog open={recoveryDialogOpen} onClose={() => { if (!recoverySaving) setRecoveryDialogOpen(false); }} maxWidth="sm" fullWidth>
        <DialogTitle>Verificér lokal ClientFlow-genopretning</DialogTitle>
        <DialogContent>
          <Alert severity="warning" sx={{ mb: 2 }}>
            Bekræft KUN efter fysisk kontrol af aktiv release og symlink, activation_intent=None,
            RECOVERY STATE: PASS, NeedDaemonReload=no og aktive ClientFlow-tjenester.
            Denne kvittering genskaber ikke klienten og starter ingen opdatering.
          </Alert>
          <FormControlLabel
            control={<Checkbox checked={recoveryConfirmed} onChange={(e) => setRecoveryConfirmed(e.target.checked)} />}
            label="Jeg har verificeret den faktiske lokale genopretning på denne klient"
          />
          <TextField
            fullWidth multiline minRows={3} sx={{ mt: 2 }} label="Begrundelse og lokal kontrol"
            value={recoveryReason} onChange={(e) => setRecoveryReason(e.target.value)}
            slotProps={{ htmlInput: { maxLength: 500 } }}
            helperText="Mindst 12 tegn, højst 500. Ingen passwords eller tokens."
          />
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setRecoveryDialogOpen(false)} disabled={recoverySaving}>Annuller</Button>
          <Button variant="contained" disabled={!recoveryConfirmed || recoveryReason.trim().length < 12 || recoverySaving || !installedVersion} onClick={confirmLocalRecovery}>
            {recoverySaving ? "Registrerer…" : "Kvittér gendannelse"}
          </Button>
        </DialogActions>
      </Dialog>
      {catalogLoading && (
        <Typography variant="caption" sx={{ color: MUTED, mt: 1 }}>Henter godkendte ClientFlow-versioner…</Typography>
      )}
      {catalogError && (
        <Alert severity="error" sx={{ mt: 1 }} action={
          <Button color="inherit" size="small" onClick={() => setCatalogRetryKey((previous) => previous + 1)}>Prøv igen</Button>
        }>
          Kunne ikke hente ClientFlow-versionskataloget: {catalogError}
        </Alert>
      )}
      {!catalogLoading && !catalogError && releaseCatalog && !standardBaseline && selectableReleases.length === 0 && (
        <Alert severity="info" sx={{ mt: 1 }}>{installedVersion ? "Ingen kompatibel ClientFlow-opdatering i det aktuelle katalog." : "Installeret version er endnu ikke verificeret."}</Alert>
      )}
      {managedNotice?.retry && !inProgress && !catalogLoading && !catalogError && (
        <Button size="small" color="info" onClick={() => setCatalogRetryKey((previous) => previous + 1)} sx={{ mt: 1 }}>Kontrollér opdatering igen</Button>
      )}
      {selectedReleaseRequiresReboot && !disabled && !sameVersionSelected && !showPanel && (
        <Alert severity="info" sx={{ mt: 1 }}>
          v{targetVersionLabel} kræver én kontrolleret genstart efter grøn ClientFlow-activation, før reboot/reconnect-gaten er afsluttet.
        </Alert>
      )}
      {showPanel && (
        <Box sx={{ mt: 1, p: 1, borderRadius: 2, background: stateIsError ? "rgba(248,113,113,0.10)" : stateIsWarning ? "rgba(251,191,36,0.10)" : "rgba(56,189,248,0.10)", border: stateIsError ? "1px solid rgba(248,113,113,0.28)" : stateIsWarning ? "1px solid rgba(251,191,36,0.28)" : "1px solid rgba(56,189,248,0.24)" }}>
          <Stack direction="row" spacing={1} useFlexGap sx={{ alignItems: "center", justifyContent: "space-between", flexWrap: "wrap" }}>
            <Stack spacing={0.15} sx={{ minWidth: 0 }}>
              <Typography variant="caption" sx={{ color: MUTED, fontWeight: 850 }}>ClientFlow-opdatering</Typography>
              <Stack direction="row" spacing={1} sx={{ alignItems: "center", minWidth: 0 }}>
                {(starting || inProgress) && <CircularProgress size={15} sx={{ color: "#7dd3fc" }} />}
                <Typography variant="body2" sx={{ color: TEXT, fontWeight: 900 }}>{meta.label}{deployment?.target_version ? ` · v${deployment.target_version}` : ""}</Typography>
              </Stack>
            </Stack>
            {meta.index >= 0 && inProgress && <Typography variant="caption" sx={{ color: MUTED }}>Trin {meta.index + 1} / {CLIENTFLOW_DEPLOYMENT_STEPS.length}</Typography>}
          </Stack>
          <Typography variant="body2" sx={{ mt: 0.5, color: stateIsError ? "#fca5a5" : MUTED }}>
            {error || meta.description}
          </Typography>
          <Stack direction="row" spacing={0.5} sx={{ my: 1.5 }} role="group" aria-label="Faktiske ClientFlow-opdateringstrin">
            {CLIENTFLOW_DEPLOYMENT_STEPS.map((step, index) => {
              const passed = stateIsSuccess || (inProgress && meta.index >= 0 && index < meta.index);
              const activeStep = inProgress && index === meta.index;
              return <Box key={step.key} title={step.label} aria-label={`${step.label}: ${passed ? "passeret" : activeStep ? "aktuelt" : "ikke bekræftet"}`}
                sx={{ flex: 1, height: 8, borderRadius: 999, background: passed ? "#22c55e" : activeStep ? "#38bdf8" : "rgba(148,163,184,0.20)" }} />;
            })}
          </Stack>
          {(requestedAt || updatedAt || finishedAt) && (
            <Stack direction="row" spacing={1.25} useFlexGap sx={{ flexWrap: "wrap", mt: 0.75 }}>
              {requestedAt && <Typography variant="caption" sx={{ color: MUTED }}>Bestilt: {requestedAt}</Typography>}
              {updatedAt && <Typography variant="caption" sx={{ color: MUTED }}>State ændret: {updatedAt}</Typography>}
              {finishedAt && <Typography variant="caption" sx={{ color: MUTED }}>Afsluttet: {finishedAt}</Typography>}
            </Stack>
          )}
          {stateIsSuccess && deploymentRequiresReboot && (
            <Alert severity="warning" sx={{ mt: 1 }}>
              ClientFlow er aktiv, men denne release kræver nu én kontrolleret genstart via System. Verificér reconnect efter reboot, før deploymenten betragtes som operationelt afsluttet.
            </Alert>
          )}
          {error && <Typography variant="body2" sx={{ mt: 0.75, color: "#f87171", fontWeight: 700 }}>Fejl: {error}</Typography>}
        </Box>
      )}
      <ClientFlowHistoryOnDemand clientId={clientId} />

      <Dialog open={Boolean(standardIntent)} onClose={closeStandardUpdate} maxWidth="sm" fullWidth>
        <DialogTitle>Bekræft ClientFlow {standardIntent?.authority.target_version}-opdatering</DialogTitle>
        <DialogContent>
          <Alert severity="warning" sx={{ mb: 2 }}>Klient #{standardIntent?.clientId}: {standardIntent?.sourceVersion} → {standardIntent?.authority.target_version}. Kioskbrowseren kan blive lukket, og klienten genstarter under opdateringen. Bestillingen registreres automatisk i auditloggen.</Alert>
          <TextField autoFocus fullWidth type="password" autoComplete="current-password" label="Genbekræft din adgangskode" value={standardPassword} onChange={(event) => setStandardPassword(event.target.value)} disabled={starting} />
        </DialogContent>
        <DialogActions>
          <Button onClick={closeStandardUpdate} disabled={starting}>Annuller</Button>
          <Button variant="contained" disabled={disabled || !standardEligible || !standardPassword} onClick={confirmStandardUpdate}>Bestil opdatering</Button>
        </DialogActions>
      </Dialog>
      <Dialog open={updateReasonDialogOpen && !standardBaseline} onClose={() => setUpdateReasonDialogOpen(false)} maxWidth="sm" fullWidth>
        <DialogTitle>{isDowngrade ? "Bekræft ClientFlow-nedgradering" : "Bekræft ClientFlow-opdatering"}</DialogTitle>
        <DialogContent>
          <Alert severity={isDowngrade ? "warning" : "info"} sx={{ mb: 2 }}>
            Du er ved at ændre ClientFlow fra {installedVersion ? `v${installedVersion}` : "en ukendt version"} til v{resolvedSelectedVersion}.
            {isDowngrade ? " Nedgraderingen logges som en kritisk administratorhandling." : " Opdateringen registreres automatisk i auditloggen."}
          </Alert>
          {isDowngrade && <TextField autoFocus fullWidth multiline minRows={3} label="Begrundelse" value={updateReason} onChange={(event) => setUpdateReason(event.target.value)} helperText={`${updateReason.trim().length}/500 · obligatorisk`} slotProps={{ htmlInput: { maxLength: 500 } }} />}
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setUpdateReasonDialogOpen(false)}>Annuller</Button>
          <Button color={isDowngrade ? "warning" : "primary"} variant="contained" disabled={(isDowngrade && !updateReason.trim()) || starting || inProgress || disabled} onClick={confirmClientFlowUpdate}>
            {isDowngrade ? "Bekræft nedgradering" : "Bestil ClientFlow-opdatering"}
          </Button>
        </DialogActions>
      </Dialog>
    </Box>
  );
}


const UBUNTU_STEP_PHASE_MAP = {
  os_update_requested: "requested",
  os_update_started: "starting",
  os_update_fetching: "checking",
  os_upgrading: "installing",
  os_update_installing: "installing",
  os_cleanup: "cleanup",
  os_update_cleanup: "cleanup",
  os_rebooting: "rebooting",
  os_update_complete: "success",
  os_update_none: "up_to_date",
  os_update_failed: "error",
  os_update_reset: "ready",
};

const UBUNTU_REPORTED_STATUS_MAP = {
  ready: "ready",
  running: "installing",
  starting: "starting",
  checking: "checking",
  installing: "installing",
  cleanup: "cleanup",
  rebooting: "rebooting",
  success: "success",
  completed: "success",
  complete: "success",
  up_to_date: "up_to_date",
  error: "error",
};

const UBUNTU_PHASE_LABELS = {
  ready: "Klar",
  updates_available: "Pakker klar",
  requested: "Afventer klient",
  starting: "Starter",
  checking: "Henter pakkeliste",
  installing: "Installerer pakker",
  cleanup: "Rydder op",
  success: "Opdateret",
  up_to_date: "Allerede opdateret",
  error: "Fejl",
};

function getUbuntuStep(client) {
  return String(
    client?.ubuntu_update_step ||
    client?.os_update_step ||
    ""
  ).trim().toLowerCase();
}

function getUbuntuStepPhase(client) {
  return UBUNTU_STEP_PHASE_MAP[getUbuntuStep(client)] || null;
}

function getUbuntuHumanMessage(client, localStatus = {}) {
  // Terminal status for the correlated canonical System command is
  // authoritative. A previously queued local "afventer System-agent" message
  // must not mask a later server-side failure, including in-doubt outcomes.
  const status = String(client?.ubuntu_update_status || "").trim().toLowerCase();
  if (status === "error") {
    if (client?.ubuntu_update_error === "system_command_in_doubt") {
      return "Ubuntu-opdateringen fejlede; resultatet skal kontrolleres lokalt. Kontrollér APT-/dpkg-logs og System-brokerjournal, før du forsøger igen.";
    }
    return String(
      client?.ubuntu_update_error || client?.ubuntu_update_message || localStatus.error || "Ubuntu-opdateringen fejlede"
    ).trim();
  }
  if (status === "success") {
    return String(client?.ubuntu_update_message || "Ubuntu-opdatering gennemført").trim();
  }
  if (localStatus.error) return localStatus.error;
  if (localStatus.message) return localStatus.message;

  const candidates = [
    client?.os_update_message,
    client?.ubuntu_update_message,
  ];

  for (const value of candidates) {
    const text = String(value ?? "").trim();
    if (!text) continue;
    // Undgå at vise rå step-navne som brugerbesked.
    if (/^os_update_|^os_upgrading$|^os_cleanup$/i.test(text)) continue;
    return text;
  }

  return "";
}

function getUbuntuSearchText(client) {
  return [
    client?.os_update_status,
    client?.ubuntu_update_status,
    client?.last_os_update_status,
  ]
    .map((value) => String(value ?? "").trim())
    .filter(Boolean)
    .join(" · ")
    .toLowerCase();
}

function normalizeUbuntuPhase(client, localStatus = {}) {
  if (localStatus.error) return "error";

  const reportedStatus = String(client?.ubuntu_update_status || client?.os_update_status || "").trim().toLowerCase();
  const reportedPhase = UBUNTU_REPORTED_STATUS_MAP[reportedStatus] || null;
  const step = getUbuntuStep(client);
  const stepPhase = UBUNTU_STEP_PHASE_MAP[step] || null;
  const text = getUbuntuSearchText(client);
  const pendingOsUpdate = client?.pending_os_update === true;
  const pendingReboot = client?.pending_reboot === true;
  const count = getUbuntuUpdateCount(client);

  // Canonical System command projection owns completion. Service-unit telemetry
  // remains diagnostics only and must never decide whether the action is busy.
  const completedWithoutPending = !pendingOsUpdate && !pendingReboot &&
    ["success", "up_to_date", "error", "ready"].includes(reportedStatus);
  if (completedWithoutPending && (stepPhase === "rebooting" || UBUNTU_UPDATE_BUSY_STEPS.has(stepPhase))) {
    if (text.includes("fejl") || text.includes("failed") || text.includes("error")) return "error";
    if (text.includes("ingen opdateringer") || text.includes("up to date") || text.includes("allerede opdateret")) return "up_to_date";
    return "success";
  }

  if (reportedPhase) {
    if (reportedPhase === "ready" && count === 0 && completedWithoutPending && sawUpdateCompletionText(text)) return "success";
    if (reportedPhase !== "ready") return reportedPhase;
  }

  if (stepPhase) return stepPhase;

  if (
    text.includes("fejl") ||
    text.includes("failed") ||
    text.includes("error") ||
    text.includes("exitkode") ||
    text.includes("exit code")
  ) {
    return "error";
  }

  if (sawUpdateCompletionText(text)) {
    return "success";
  }

  if (text.includes("ingen opdateringer") || text.includes("up to date") || text.includes("allerede opdateret")) {
    return "up_to_date";
  }

  if (text.includes("rydder op") || text.includes("cleanup") || text.includes("os_cleanup")) {
    return "cleanup";
  }

  if (
    text.includes("installerer") ||
    text.includes("installing") ||
    text.includes("opgraderer") ||
    text.includes("upgrading") ||
    text.includes("os_upgrading")
  ) {
    return "installing";
  }

  if (
    text.includes("henter pakkeliste") ||
    text.includes("pakkeliste") ||
    text.includes("apt update") ||
    text.includes("package list")
  ) {
    return "checking";
  }

  if (pendingOsUpdate) {
    if (UBUNTU_UPDATE_BUSY_STEPS.has(localStatus.phase)) return localStatus.phase;
    return "requested";
  }

  // Hvis frontend selv tidligere så et busy-step, men klienten nu er idle/Klar,
  // afsluttes visningen i stedet for at hænge på sidste lokale step.
  if (UBUNTU_UPDATE_BUSY_STEPS.has(localStatus.phase)) {
    if (completedWithoutPending) {
      if (count === 0) return "success";
      return "success";
    }
    return localStatus.phase;
  }

  if (["success", "up_to_date", "error"].includes(localStatus.phase)) return localStatus.phase;

  if (count === 0) return "up_to_date";
  if (count > 0) return "updates_available";
  return "ready";
}

function sawUpdateCompletionText(text) {
  const value = String(text || "").toLowerCase();
  return (
    value.includes("opdatering gennemført") ||
    value.includes("gennemført") ||
    value.includes("completed") ||
    value.includes("complete") ||
    value.includes("ingen genstart nødvendig")
  );
}

function getUbuntuUpdateStepMeta(phase, updateCount = null) {
  const st = String(phase || "ready").trim().toLowerCase();

  if (st === "ready") {
    return { label: "Klar", description: "Klienten er klar til Ubuntu-tjek.", index: -1, progress: 0 };
  }

  if (st === "updates_available") {
    return {
      label: "Pakker klar",
      description: updateCount > 0 ? `${updateCount} pakke(r) kan installeres.` : "Der er Ubuntu-pakker klar.",
      index: -1,
      progress: 0,
    };
  }

  if (st === "success") {
    return { label: "Opdateret", description: "Ubuntu-opdateringen er gennemført.", index: UBUNTU_UPDATE_STEPS.length, progress: 100 };
  }

  if (st === "up_to_date") {
    return { label: "Allerede opdateret", description: "Klienten har ingen Ubuntu-pakker klar.", index: UBUNTU_UPDATE_STEPS.length, progress: 100 };
  }

  if (st === "error") {
    return { label: "Fejl", description: "Ubuntu-opdateringen fejlede.", index: -1, progress: 100 };
  }

  const index = UBUNTU_UPDATE_STEPS.findIndex((step) => step.key === st);
  if (index >= 0) {
    const step = UBUNTU_UPDATE_STEPS[index];
    return { ...step, index };
  }

  return { label: UBUNTU_PHASE_LABELS[st] || st || "Ukendt", description: "Ukendt Ubuntu-opdateringsstatus.", index: -1, progress: 0 };
}

function getUbuntuPhaseTimestamp(client) {
  return (
    client?.os_update_updated_at ||
    client?.ubuntu_update_updated_at ||
    client?.chrome_last_updated ||
    client?.last_chrome_updated ||
    null
  );
}

function UbuntuUpdateControl({ client, clientOnline, showSnackbar, onStarted, clientflowUpdateInProgress = false }) {
  const [starting, setStarting] = React.useState(false);
  const [localStatus, setLocalStatus] = React.useState({
    phase: null,
    message: "",
    error: "",
    requestedAt: null,
    startedAt: null,
    finishedAt: null,
  });
  const [feedbackVisible, setFeedbackVisible] = React.useState(false);
  const [polling, setPolling] = React.useState(false);
  const [sawBusyState, setSawBusyState] = React.useState(false);
  const requestStartedAtRef = React.useRef(null);
  const requestCommandIdRef = React.useRef(null);

  const inventoryView = ubuntuInventoryView(client);
  const updateCount = inventoryView.count;
  const phase = normalizeUbuntuPhase(client, localStatus);
  const meta = getUbuntuUpdateStepMeta(phase, updateCount);
  const inProgress = UBUNTU_UPDATE_BUSY_STEPS.has(phase) || !!client?.pending_os_update || starting;
  const otherUpdateInProgress =
    !inProgress &&
    (clientflowUpdateInProgress || client?.pending_firmware_update === true || String(client?.state || "").trim().toLowerCase() === "updating");
  const finished = phase === "success" || phase === "up_to_date" || phase === "error";
  const ubuntuVersion = client?.ubuntu_version || "ukendt";
  const message = getUbuntuHumanMessage(client, localStatus);
  const error = localStatus.error || (phase === "error" ? message : "");

  const requestedAt = formatUpdateDateTime(localStatus.requestedAt);
  const startedAt = formatUpdateDateTime(localStatus.startedAt);
  const finishedAt = formatUpdateDateTime(localStatus.finishedAt);

  const showPanel = inProgress || starting || polling || feedbackVisible;

  const statusText = starting
    ? "Sender forespørgsel"
    : phase === "up_to_date"
    ? "Opdateret til seneste pakker"
    : phase === "success"
    ? "Seneste opdatering gennemført"
    : phase === "error"
    ? "Seneste opdatering fejlede"
    : phase === "updates_available"
    ? inventoryView.label
    : inProgress
    ? meta.label
    : otherUpdateInProgress
    ? "Afventer anden opdatering"
    : "Klar til tjek";

  const statusColor = phase === "error"
    ? "#f87171"
    : phase === "success" || phase === "up_to_date"
    ? "#22c55e"
    : phase === "updates_available"
    ? "#fbbf24"
    : inProgress
    ? "#38bdf8"
    : otherUpdateInProgress
    ? "#fbbf24"
    : MUTED;

  React.useEffect(() => {
    const stepPhase = getUbuntuStepPhase(client);
    const timestamp = getUbuntuPhaseTimestamp(client) || new Date().toISOString();
    const expectedCommandId = String(requestCommandIdRef.current || "");
    const observedCommandId = String(client?.ubuntu_update_command_id || "");

    // A terminal/busy projection belongs to exactly one canonical System
    // command. Ignore an older command while a newly queued request is waiting
    // for the hot projection to catch up. This prevents impossible timelines
    // where a new "Bestilt" inherits an earlier command's failure timestamps.
    if (expectedCommandId && observedCommandId !== expectedCommandId) {
      return;
    }

    if (stepPhase && UBUNTU_UPDATE_BUSY_STEPS.has(stepPhase)) {
      setSawBusyState(true);
      setFeedbackVisible(true);
      setPolling(true);
      setLocalStatus((prev) => ({
        ...prev,
        phase: stepPhase,
        error: "",
        requestedAt: prev.requestedAt || requestStartedAtRef.current || timestamp,
        startedAt: prev.startedAt || (stepPhase !== "requested" ? timestamp : null),
        message: getUbuntuHumanMessage(client, prev) || prev.message,
      }));
      return;
    }

    if (stepPhase && ["success", "up_to_date", "error"].includes(stepPhase)) {
      const shouldShowTerminalFeedback =
        polling ||
        sawBusyState ||
        Boolean(requestStartedAtRef.current) ||
        client?.pending_os_update === true;

      setLocalStatus((prev) => ({
        ...prev,
        phase: stepPhase,
        requestedAt: prev.requestedAt || requestStartedAtRef.current || (shouldShowTerminalFeedback ? timestamp : null),
        startedAt: prev.startedAt || (shouldShowTerminalFeedback ? timestamp : null),
        finishedAt: prev.finishedAt || (shouldShowTerminalFeedback ? timestamp : null),
        error: stepPhase === "error" ? (getUbuntuHumanMessage(client, prev) || "Ubuntu-opdateringen fejlede") : "",
        message: shouldShowTerminalFeedback ? (getUbuntuHumanMessage(client, prev) || prev.message) : prev.message,
      }));
      setFeedbackVisible(shouldShowTerminalFeedback);
      setPolling(false);
      setSawBusyState(false);
      return;
    }

    if (client?.pending_os_update) {
      setSawBusyState(true);
      setFeedbackVisible(true);
      setPolling(true);
      setLocalStatus((prev) => ({
        ...prev,
        phase: UBUNTU_UPDATE_BUSY_STEPS.has(prev.phase) ? prev.phase : "requested",
        requestedAt: prev.requestedAt || requestStartedAtRef.current || timestamp,
        error: "",
      }));
    }
  }, [client, polling, sawBusyState]);

  // The parent /chrome-status hot poll already carries every Ubuntu field.
  // React to those prop changes directly instead of starting a second full-
  // client DB poll while an update is running.
  React.useEffect(() => {
    if (!polling || inProgress || !sawBusyState) return;
    const terminalPhase = ["success", "up_to_date", "error"].includes(phase) ? phase : "success";
    setLocalStatus((prev) => ({
      ...prev,
      phase: terminalPhase,
      finishedAt: prev.finishedAt || new Date().toISOString(),
    }));
    setFeedbackVisible(true);
    setPolling(false);
    setSawBusyState(false);
  }, [polling, inProgress, sawBusyState, phase]);

  React.useEffect(() => {
    if (!polling || inProgress || sawBusyState || !requestStartedAtRef.current) return undefined;
    const startedAtMs = new Date(requestStartedAtRef.current).getTime();
    const elapsed = Number.isFinite(startedAtMs) ? Date.now() - startedAtMs : 0;
    const remaining = Math.max(0, UBUNTU_REQUEST_WAIT_TIMEOUT_MS - elapsed);
    const timer = window.setTimeout(() => {
      setLocalStatus((prev) => ({
        ...prev,
        phase: "error",
        error: "Ubuntu-opdateringen svarede ikke inden for timeout. Brug remote terminal eller reset Ubuntu-update-status.",
        finishedAt: new Date().toISOString(),
      }));
      setFeedbackVisible(true);
      setPolling(false);
    }, remaining);
    return () => window.clearTimeout(timer);
  }, [polling, inProgress, sawBusyState]);

  React.useEffect(() => {
    if (!feedbackVisible || inProgress || starting || polling) return undefined;
    const timer = window.setTimeout(() => {
      setFeedbackVisible(false);
      if (phase !== "error") {
        requestStartedAtRef.current = null;
        setLocalStatus((prev) => ({
          ...prev,
          phase: null,
          message: "",
          error: "",
          requestedAt: null,
          startedAt: null,
          finishedAt: null,
        }));
      }
    }, UBUNTU_FINISHED_FEEDBACK_MS);
    return () => window.clearTimeout(timer);
  }, [feedbackVisible, inProgress, starting, polling, phase]);

  const startUbuntuUpdate = async (event) => {
    event?.preventDefault?.();
    event?.stopPropagation?.();
    if (disabled) return;

    const now = new Date().toISOString();
    setStarting(true);
    setLocalStatus({
      phase: "requested",
      message: "Ubuntu-opdatering er sendt til klienten",
      error: "",
      requestedAt: now,
      startedAt: null,
      finishedAt: null,
    });
    setFeedbackVisible(true);
    setPolling(true);
    setSawBusyState(false);
    requestStartedAtRef.current = now;

    try {
      const res = await requestOsUpdate(client.id);
      const commandId = String(res?.command_id || "").trim();
      if (!commandId) throw new Error("Backend returnerede ikke command-id for Ubuntu-opdateringen");
      requestCommandIdRef.current = commandId;
      const responseMessage = res?.ubuntu_update_message || res?.message || res?.detail || "Ubuntu-opdatering er sendt til klienten";
      setLocalStatus((prev) => ({
        ...prev,
        phase: "requested",
        message: responseMessage,
        requestedAt: prev.requestedAt || now,
      }));
      showSnackbar?.({ message: responseMessage, severity: "success" });
      await onStarted?.({ optimistic: true, commandId });
    } catch (err) {
      requestCommandIdRef.current = null;
      const errMessage = err?.message || "Kunne ikke starte Ubuntu-opdatering";
      setLocalStatus((prev) => ({
        ...prev,
        phase: "error",
        error: errMessage,
        message: errMessage,
        finishedAt: new Date().toISOString(),
      }));
      setFeedbackVisible(true);
      setPolling(false);
      showSnackbar?.({ message: `Fejl: ${errMessage}`, severity: "error" });
    } finally {
      setStarting(false);
    }
  };

  const disabled = !ubuntuInstallAllowed(client, { clientOnline,
    busy: starting || inProgress || polling || otherUpdateInProgress });

  return (
    <Box sx={{ p: 1.15, borderRadius: 2, background: FIELD_BG, border: `1px solid ${BORDER}` }}>
      <UpdateSummary
        title="Ubuntu-opdatering"
        installedLabel="Installeret Ubuntu"
        installed={ubuntuVersion}
        targetLabel="Tilgængelige pakker"
        target={updateCount === null ? "Ukendt" : updateCount}
        status={inProgress || phase === "error" || otherUpdateInProgress ? statusText : inventoryView.label}
        statusColor={inProgress || phase === "error" || otherUpdateInProgress ? statusColor : inventoryView.level === "ok" || inventoryView.level === "warn" ? "#22c55e" : MUTED}
        helper={client?.ubuntu_update_inventory?.checked_at ? "Kontrolleret: " + formatUpdateDateTime(client.ubuntu_update_inventory.checked_at) : null}
        action={<Button fullWidth size="medium" variant="contained" color="primary" startIcon={starting || inProgress ? <CircularProgress size={16} color="inherit" /> : <SystemUpdateAltIcon />} disabled={disabled} type="button" onClick={startUbuntuUpdate} sx={{ borderRadius: 2, fontWeight: 850 }}>
          {starting || inProgress ? "Opdaterer Ubuntu…" : polling ? "Afventer opdateringsstatus…" : updateCount === 0 ? "Ingen Ubuntu-opdateringer" : "Installer Ubuntu-opdateringer"}
        </Button>}
      />
      {showPanel && (
        <Box
          sx={{
            mt: 1,
            p: 1,
            borderRadius: 2,
            background: phase === "error" ? "rgba(248,113,113,0.10)" : "rgba(56,189,248,0.10)",
            border: phase === "error" ? "1px solid rgba(248,113,113,0.28)" : "1px solid rgba(56,189,248,0.24)",
          }}
        >
          <Stack
            direction="row"
            spacing={1}
            useFlexGap
            sx={{
              alignItems: "center",
              justifyContent: "space-between",
              flexWrap: "wrap"
            }}>
            <Stack spacing={0.15} sx={{
              minWidth: 0
            }}>
              <Typography variant="caption" sx={{ color: MUTED, fontWeight: 850, textTransform: "uppercase", letterSpacing: 0.6 }}>
                Detaljeret procesforløb
              </Typography>
              <Stack
                direction="row"
                spacing={1}
                sx={{
                  alignItems: "center",
                  minWidth: 0
                }}>
                {(starting || UBUNTU_UPDATE_BUSY_STEPS.has(phase)) && <CircularProgress size={15} sx={{ color: "#7dd3fc" }} />}
                <Typography variant="body2" sx={{ color: TEXT, fontWeight: 900 }}>
                  {meta.label}{ubuntuVersion ? ` · ${ubuntuVersion}` : ""}
                </Typography>
              </Stack>
            </Stack>
            {UBUNTU_UPDATE_BUSY_STEPS.has(phase) && (
              <Typography variant="caption" sx={{ color: MUTED }}>
                Trin {Math.max(meta.index + 1, 1)} / {UBUNTU_UPDATE_STEPS.length}
              </Typography>
            )}
          </Stack>

          <Typography variant="body2" sx={{ mt: 0.5, color: phase === "error" ? "#fca5a5" : MUTED }}>
            {error || message || (starting ? "Sender Ubuntu-kontrol til backend og afventer status…" : meta.description)}
          </Typography>

          {(UBUNTU_UPDATE_BUSY_STEPS.has(phase) || phase === "success" || phase === "up_to_date") && (
            <Box sx={{ mt: 1, height: 6, borderRadius: 999, background: "rgba(15,23,42,0.75)", overflow: "hidden" }}>
              <Box
                sx={{
                  height: "100%",
                  width: `${Math.max(6, Math.min(100, meta.progress || 6))}%`,
                  borderRadius: 999,
                  background: phase === "success" || phase === "up_to_date" ? "#22c55e" : "#38bdf8",
                  transition: "width 250ms ease",
                }}
              />
            </Box>
          )}

          <UpdateStepTimeline
            steps={UBUNTU_UPDATE_STEPS}
            currentIndex={meta.index}
            terminal={phase === "success" || phase === "up_to_date"}
            error={phase === "error"}
          />

          {(requestedAt || startedAt || finishedAt) && (
            <Stack
              direction="row"
              spacing={1.25}
              useFlexGap
              sx={{
                flexWrap: "wrap",
                mt: 0.75
              }}>
              {requestedAt && <Typography variant="caption" sx={{ color: MUTED }}>Bestilt: {requestedAt}</Typography>}
              {startedAt && <Typography variant="caption" sx={{ color: MUTED }}>Startet: {startedAt}</Typography>}
              {finishedAt && <Typography variant="caption" sx={{ color: MUTED }}>Færdig: {finishedAt}</Typography>}
            </Stack>
          )}

          {(error || phase === "error") && (
            <Typography variant="body2" sx={{ mt: 0.75, color: "#f87171", fontWeight: 700 }}>
              Fejl: {error || message || "Klienten rapporterede en fejl under Ubuntu-opdateringen."}
            </Typography>
          )}
        </Box>
      )}
    </Box>
  );
}

function normalize(value) {
  return String(value ?? "").trim();
}

function normalizeNetworkStatus(value) {
  return String(value || "").trim().toLowerCase();
}

function networkStatusLevel(client) {
  const status = normalizeNetworkStatus(client?.network_status);
  if (client?.network_has_connection === false || ["no_network", "disconnected", "missing"].includes(status)) return "error";
  if (status === "ok" || client?.network_has_connection === true) return "ok";
  return "warn";
}

function networkStatusMessage(client) {
  if (client?.network_status_message) return client.network_status_message;
  const type = normalize(client?.active_network_type);
  const ip = normalize(client?.active_network_ip || client?.wifi_ip_address || client?.lan_ip_address);
  if (type || ip) return `Seneste netværksdiagnostik${type ? `: ${type}` : ""}${ip ? ` · ${ip}` : ""}`;
  return "Netværksdiagnostik ukendt";
}

function isNetworkUnavailable(client) {
  const status = normalizeNetworkStatus(client?.network_status);
  return client?.network_has_connection === false || ["no_network", "disconnected", "missing"].includes(status);
}

function formatDateTime(value, withSeconds = false) {
  if (!value) return "ukendt";
  const raw = String(value);
  const date = new Date(raw.endsWith("Z") || /[+-]\d{2}:?\d{2}$/.test(raw) ? raw : `${raw}Z`);
  if (Number.isNaN(date.getTime())) return "ukendt";

  return new Intl.DateTimeFormat("da-DK", {
    timeZone: "Europe/Copenhagen",
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: withSeconds ? "2-digit" : undefined,
    hour12: false,
  }).format(date);
}

function formatUptime(value) {
  if (value === null || value === undefined || value === "") return "ukendt";
  const raw = String(value).trim();

  let totalSeconds = Number.parseInt(raw, 10);
  if (raw.includes(":")) {
    const parts = raw.split(":").map((part) => Number.parseInt(part, 10) || 0);
    if (parts.length === 3) totalSeconds = parts[0] * 3600 + parts[1] * 60 + parts[2];
    if (parts.length === 2) totalSeconds = parts[0] * 60 + parts[1];
  }
  if (raw.includes("-") && raw.includes(":")) {
    const [days, hms] = raw.split("-");
    const [h = "0", m = "0", s = "0"] = hms.split(":");
    totalSeconds = (Number.parseInt(days, 10) || 0) * 86400 +
      (Number.parseInt(h, 10) || 0) * 3600 +
      (Number.parseInt(m, 10) || 0) * 60 +
      (Number.parseInt(s, 10) || 0);
  }

  if (!Number.isFinite(totalSeconds) || totalSeconds < 0) return raw || "ukendt";

  const days = Math.floor(totalSeconds / 86400);
  const hours = Math.floor((totalSeconds % 86400) / 3600);
  const mins = Math.floor((totalSeconds % 3600) / 60);
  const secs = totalSeconds % 60;

  if (days > 0) return `${days} d. ${hours} t. ${mins} min.`;
  if (hours > 0) return `${hours} t. ${mins} min.`;
  return `${mins} min. ${secs} sek.`;
}

function isCanonicalKioskUrl(value) {
  const raw = String(value || "").trim();
  if (!raw) return true;
  if (raw.length > 2048) return false;
  const candidate = raw.includes("://") ? raw : `https://${raw}`;
  try {
    const parsed = new URL(candidate);
    if (parsed.username || parsed.password || !parsed.hostname) return false;
    if (parsed.protocol === "https:") return true;
    return parsed.protocol === "http:" && ["localhost", "127.0.0.1"].includes(parsed.hostname.toLowerCase());
  } catch {
    return false;
  }
}


function normalizeLocalManagementStatus(value) {
  return String(value ?? "unknown").trim().toLowerCase();
}

function getLocalManagementMeta(status) {
  const st = normalizeLocalManagementStatus(status);
  if (st === "pending") return { label: "Afventer klient", color: "warning" };
  if (st === "running") return { label: "Udføres", color: "info" };
  if (st === "success") return { label: "Gennemført", color: "success" };
  if (st === "error") return { label: "Fejl", color: "error" };
  if (st === "ready") return { label: "Ingen aktiv handling", color: "default" };
  return { label: "Ikke verificeret", color: "default" };
}

function pickLocalManagementFields(source = {}, commandResponse = false) {
  const field = (name) => source?.[commandResponse ? name : "local_management_" + name] ?? null;
  return {
    action: field("action"),
    request_id: field("request_id"),
    desired_hostname: field("desired_hostname"),
    status: field("status"),
    message: field("message"),
    requested_at: field("requested_at"),
    started_at: field("started_at"),
    finished_at: field("finished_at"),
    error: field("error"),
  };
}

function getLocalManagementActionLabel(action) {
  const a = String(action || "").trim().toLowerCase();
  if (a === "cfadmin_password") return "Skift cfadmin-adgangskode";
  if (a === "hostname") return "Skift klientnavn/hostname";
  return "Lokal klientstyring";
}

function formatDateShort(date) {
  const dayName = UKEDAGE[date.getDay()];
  const day = String(date.getDate()).padStart(2, "0");
  const month = String(date.getMonth() + 1).padStart(2, "0");
  return `${dayName} ${day}.${month}`;
}

function startOfLocalDay(value) {
  const d = new Date(value);
  d.setHours(0, 0, 0, 0);
  return d;
}

function getLocalDateKey(date) {
  const d = startOfLocalDay(date);
  const yyyy = d.getFullYear();
  const mm = String(d.getMonth() + 1).padStart(2, "0");
  const dd = String(d.getDate()).padStart(2, "0");
  return `${yyyy}-${mm}-${dd}`;
}

function parseTimeMinutes(value) {
  const raw = String(value || "").trim();
  const match = raw.match(/^(\d{1,2})[:.](\d{2})/);
  if (!match) return null;
  const hours = Number.parseInt(match[1], 10);
  const minutes = Number.parseInt(match[2], 10);
  if (!Number.isFinite(hours) || !Number.isFinite(minutes)) return null;
  if (hours < 0 || hours > 23 || minutes < 0 || minutes > 59) return null;
  return hours * 60 + minutes;
}

function getMinutesSinceMidnight(date) {
  return date.getHours() * 60 + date.getMinutes();
}

function formatTimeRange(entry) {
  if (!entry || entry.status !== "on") return "Ingen drift";
  return `${entry.powerOn || "?"}–${entry.powerOff || "?"}`;
}

function calendarEntryIsActive(data) {
  if (!data || typeof data !== "object") return false;
  const status = String(data.status ?? "").trim().toLowerCase();
  if (["off", "closed", "lukket", "slukket", "false", "0", "nej", "no"].includes(status)) return false;
  if (["on", "open", "active", "tændt", "true", "1", "ja", "yes"].includes(status)) return true;
  return Boolean(data.onTime || data.offTime);
}

function getStatusAndTimesFromRaw(markedDays, date) {
  const shortKey = getLocalDateKey(date);
  const candidates = [
    markedDays?.[shortKey],
    markedDays?.[`${shortKey}T00:00:00`],
    markedDays?.[`${shortKey}T00:00:00.000Z`],
    Object.entries(markedDays || {}).find(([key]) => String(key).startsWith(shortKey))?.[1],
  ];

  const data = candidates.find(Boolean);
  const active = calendarEntryIsActive(data);

  if (!active) {
    return { status: "off", powerOn: "", powerOff: "", dateKey: shortKey };
  }

  return {
    status: "on",
    powerOn: data?.onTime || "",
    powerOff: data?.offTime || "",
    dateKey: shortKey,
  };
}

function getTodayRuntimeMeta(entry, now = new Date()) {
  if (!entry || entry.status !== "on") {
    return { label: "Slukket", tone: "muted", detail: "Ingen drift i dag" };
  }

  const on = parseTimeMinutes(entry.powerOn);
  const off = parseTimeMinutes(entry.powerOff);
  const current = getMinutesSinceMidnight(now);
  const range = formatTimeRange(entry);

  if (on !== null && current < on) {
    return { label: "Planlagt", tone: "info", detail: `Starter ${entry.powerOn} · ${range}` };
  }

  if (off !== null && current > off) {
    return { label: "Afsluttet", tone: "muted", detail: `Sluttede ${entry.powerOff} · ${range}` };
  }

  return { label: "Aktiv nu", tone: "success", detail: range };
}

function getNextActiveSchedule(days, now = new Date()) {
  const current = getMinutesSinceMidnight(now);

  return days.find((day, index) => {
    if (day.status !== "on") return false;
    if (index !== 0) return true;
    const off = parseTimeMinutes(day.powerOff);
    return off === null || current <= off;
  }) || null;
}

function getNextScheduleLabel(next, days) {
  if (!next) return "Ikke planlagt";
  const index = days.findIndex((day) => day.dateKey === next.dateKey);
  const prefix = index === 0 ? "I dag" : formatDateShort(next.date);
  return `${prefix} ${formatTimeRange(next)}`;
}

function getUbuntuUpdateCount(client) {
  return ubuntuInventoryView(client).count;
}

function formatUbuntuUpdates(client) {
  const count = getUbuntuUpdateCount(client);
  if (client?.pending_os_update) {
    return count && count > 0 ? `Opdatering i gang · ${count} pakke(r)` : "Opdatering i gang";
  }
  return ubuntuInventoryView(client).label;
}

function getServiceStatusColor(value) {
  const s = String(value || "").trim().toLowerCase();
  if (["kører", "aktiv", "klar", "running", "active", "success"].includes(s)) return "#22c55e";
  if (["stop", "stoppet", "inactive", "idle"].includes(s)) return MUTED;
  if (["opdaterer", "starting", "requested", "preparing", "downloading", "installing", "starter"].includes(s)) return "#38bdf8";
  if (["fejl", "failed", "error", "mangler", "not-found"].includes(s)) return "#f87171";
  return "#fbbf24";
}

function useOrganizationsList(enabled) {
  const [organizations, setOrganizations] = React.useState([]);
  const [loading, setLoading] = React.useState(false);
  const [error, setError] = React.useState("");

  React.useEffect(() => {
    if (!enabled) return;
    let cancelled = false;

    async function load() {
      setLoading(true);
      setError("");
      try {
        const data = await apiGetOrganizations();
        if (cancelled) return;
        if (Array.isArray(data)) setOrganizations(data);
        else if (Array.isArray(data?.organizations)) setOrganizations(data.organizations);
        else throw new Error("Ugyldig organisationsliste");
      } catch (err) {
        if (!cancelled) {
          setOrganizations([]);
          setError(err?.message || "Kunne ikke hente organisationer");
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    }

    load();
    return () => { cancelled = true; };
  }, [enabled]);

  return { organizations, loading, error };
}

function CopyButton({ value }) {
  const [copied, setCopied] = React.useState(false);
  const disabled = value === null || value === undefined || value === "" || value === "ukendt";

  const handleCopy = async () => {
    if (disabled) return;
    try {
      await navigator.clipboard.writeText(String(value));
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1400);
    } catch {
      // ignore
    }
  };

  return (
    <Tooltip title={copied ? "Kopieret" : "Kopiér"}>
      <span>
        <IconButton size="small" aria-label="Kopiér" onClick={handleCopy} disabled={disabled} sx={{ color: copied ? "#22c55e" : MUTED }}>
          <ContentCopyIcon sx={{ fontSize: 16 }} />
        </IconButton>
      </span>
    </Tooltip>
  );
}

function DataPanel({ title, description, action, children, compactHeader = false }) {
  return (
    <Card
      className="control-room-data-panel"
      elevation={0}
      sx={{
        height: "100%",
        borderRadius: 2,
        background: "rgba(30,41,59,0.82)",
        border: "1px solid rgba(148,163,184,0.36)",
        color: TEXT,
        boxShadow: "none",
      }}
    >
      <CardContent sx={{ p: { xs: 1.5, sm: 2 }, "&:last-child": { pb: { xs: 1.5, sm: 2 } } }}>
        <Stack
          direction={{ xs: "column", sm: "row" }}
          spacing={1}
          sx={{
            alignItems: { xs: "flex-start", sm: "center" },
            justifyContent: compactHeader ? "flex-start" : "space-between",
            mb: 2
          }}>
          <Box sx={{
            minWidth: 0
          }}>
            <Typography sx={{ fontWeight: 950, lineHeight: 1.12 }}>{title}</Typography>
            {description && <Typography variant="body2" sx={{ color: MUTED, mt: 0.2 }}>{description}</Typography>}
          </Box>
          {action && (
            <Box sx={{ flex: compactHeader ? "0 0 auto" : "0 0 auto", ml: compactHeader ? { xs: 0, sm: 0.25 } : 0 }}>
              {action}
            </Box>
          )}
        </Stack>
        {children}
      </CardContent>
    </Card>
  );
}

function InfoRow({ label, value, copy = false, color }) {
  return (
    <Box
      sx={{
        display: "grid",
        gridTemplateColumns: { xs: "1fr", sm: "minmax(130px, 180px) 1fr auto" },
        alignItems: "center",
        gap: { xs: 0.5, sm: 1 },
        py: 1,
        borderTop: `1px solid ${BORDER}`,
        minWidth: 0,
      }}
    >
      <Typography variant="caption" sx={{ color: MUTED, fontWeight: 850, textTransform: "uppercase", letterSpacing: 0.35 }}>
        {label}
      </Typography>
      <Typography sx={{ color: color || TEXT, fontWeight: 650, minWidth: 0, overflow: "hidden", textOverflow: "ellipsis" }}>
        {value || "ukendt"}
      </Typography>
      {copy && <CopyButton value={value} />}
    </Box>
  );
}

function ScheduleStrip({ markedDays, onOpenCalendar, calendarLoading, clientId, onCalendarDaySaved, organizationTimes }) {
  const [now, setNow] = React.useState(() => new Date());

  React.useEffect(() => {
    setNow(new Date());
    const timer = window.setInterval(() => setNow(new Date()), 60_000);
    return () => window.clearInterval(timer);
  }, [markedDays, calendarLoading]);
  const calendarDayStart = startOfLocalDay(now).getTime();
  const days = React.useMemo(() => {
    const result = [];
    const base = new Date(calendarDayStart);

    // Dag 0 bruges kun til det store "i dag"-kort.
    // De små kort starter i morgen, så kalenderen ikke viser i dag to gange.
    for (let i = 0; i < 7; i += 1) {
      const d = new Date(base);
      d.setDate(base.getDate() + i);
      const entry = getStatusAndTimesFromRaw(markedDays, d);
      result.push({ date: d, ...entry });
    }

    return result;
  }, [markedDays, calendarDayStart]);

  const [editDate, setEditDate] = React.useState(null);
  const [editDialogOpen, setEditDialogOpen] = React.useState(false);

  const today = days[0] || null;
  const upcomingDays = days.slice(1, 7);
  const todayMeta = getTodayRuntimeMeta(today, now);
  const scheduleWindow = [today, ...upcomingDays].filter(Boolean);
  const nextActive = getNextActiveSchedule(scheduleWindow, now);
  const activeDays = scheduleWindow.filter((day) => day.status === "on").length;
  const nextLabel = getNextScheduleLabel(nextActive, scheduleWindow);

  const openDayDialog = React.useCallback((day) => {
    if (!day?.date || !clientId) return;
    setEditDate(getLocalDateKey(day.date));
    setEditDialogOpen(true);
  }, [clientId]);

  const closeDayDialog = React.useCallback(() => {
    setEditDialogOpen(false);
  }, []);

  const handleDaySaved = React.useCallback((payload) => {
    if (typeof onCalendarDaySaved === "function") {
      onCalendarDaySaved(payload);
    }
  }, [onCalendarDaySaved]);

  const todayTone = todayMeta.tone === "success"
    ? { border: "rgba(34,197,94,0.38)", bg: "linear-gradient(160deg, rgba(34,197,94,0.22), rgba(15,23,42,0.52))", text: "#bbf7d0" }
    : todayMeta.tone === "info"
    ? { border: "rgba(56,189,248,0.34)", bg: "linear-gradient(160deg, rgba(56,189,248,0.18), rgba(15,23,42,0.52))", text: "#bae6fd" }
    : { border: BORDER, bg: "linear-gradient(160deg, rgba(100,116,139,0.18), rgba(15,23,42,0.52))", text: "#cbd5e1" };

  return (
    <DataPanel
      title="Kalender"
      compactHeader
      action={
        <Button
          size="small"
          variant="outlined"
          onClick={onOpenCalendar}
          endIcon={<OpenInNewIcon sx={{ fontSize: 16 }} />}
          sx={{ borderRadius: 999, color: TEXT, borderColor: BORDER, px: 1.3, minHeight: 30 }}
        >
          Åbn kalender
        </Button>
      }
    >
      {calendarLoading && <Alert severity="info" sx={{ mb: 1.5 }}>Henter kalender…</Alert>}
      <Grid container spacing={2} sx={{
        alignItems: "stretch"
      }}>
        <Grid
          size={{
            xs: 12,
            md: 4
          }}>
          <Box
            role={clientId ? "button" : undefined}
            tabIndex={clientId ? 0 : undefined}
            onClick={() => openDayDialog(today)}
            onKeyDown={(event) => {
              if (!clientId) return;
              if (event.key === "Enter" || event.key === " ") {
                event.preventDefault();
                openDayDialog(today);
              }
            }}
            sx={{
              height: "100%",
              minHeight: 210,
              p: { xs: 1.5, sm: 2 },
              borderRadius: 2,
              background: todayTone.bg,
              border: `1px solid ${todayTone.border}`,
              display: "flex",
              flexDirection: "column",
              justifyContent: "space-between",
              gap: 2,
              cursor: clientId ? "pointer" : "default",
              transition: "transform 0.16s ease, border-color 0.16s ease, background 0.16s ease",
              "&:hover": clientId ? {
                transform: "translateY(-1px)",
                borderColor: "rgba(56,189,248,0.38)",
              } : undefined,
              "&:focus-visible": {
                outline: "2px solid rgba(56,189,248,0.75)",
                outlineOffset: 3,
              },
            }}
          >
            <Box>
              <Typography variant="caption" sx={{ color: "#7dd3fc", fontWeight: 950, textTransform: "uppercase", letterSpacing: 0.6 }}>
                I dag · {today ? formatDateShort(today.date) : ""}
              </Typography>
              <Typography variant="h5" sx={{ mt: 0.5, fontWeight: 950, color: todayTone.text }}>
                {todayMeta.label}
              </Typography>
              <Typography sx={{ mt: 0.35, color: MUTED, fontWeight: 760 }}>
                {todayMeta.detail}
              </Typography>
            </Box>

            <Stack spacing={0.75}>
              <Typography variant="caption" sx={{ color: MUTED }}>
                Planlagte dage næste 7 dage: <b>{activeDays}</b> / {scheduleWindow.length}
              </Typography>
              <Typography variant="caption" sx={{ color: MUTED }}>
                Næste drift: <b>{nextLabel}</b>
              </Typography>
            </Stack>
          </Box>
        </Grid>

        <Grid
          size={{
            xs: 12,
            md: 8
          }}>
          <Box
            sx={{
              display: "grid",
              gridTemplateColumns: {
                xs: "repeat(1, minmax(0, 1fr))",
                sm: "repeat(2, minmax(0, 1fr))",
                md: "repeat(3, minmax(0, 1fr))",
                xl: "repeat(6, minmax(0, 1fr))",
              },
              gap: 1.15,
            }}
          >
            {upcomingDays.map((day) => {
              const active = day.status === "on";
              const label = formatDateShort(day.date);
              const stateLabel = active ? "Tændt" : "Slukket";
              const valueLabel = active ? formatTimeRange(day) : "Ingen drift";
              const dotColor = active ? "#22c55e" : "#64748b";

              return (
                <Box key={day.dateKey}>
                  <Box
                    role={clientId ? "button" : undefined}
                    tabIndex={clientId ? 0 : undefined}
                    onClick={() => openDayDialog(day)}
                    onKeyDown={(event) => {
                      if (!clientId) return;
                      if (event.key === "Enter" || event.key === " ") {
                        event.preventDefault();
                        openDayDialog(day);
                      }
                    }}
                    sx={{
                      p: { xs: 1.5, sm: 2 },
                      borderRadius: 2,
                      border: `1px solid ${active ? "rgba(34,197,94,0.30)" : BORDER}`,
                      background: active ? "rgba(34,197,94,0.09)" : "rgba(15,23,42,0.42)",
                      minHeight: 132,
                      height: "100%",
                      display: "flex",
                      flexDirection: "column",
                      justifyContent: "space-between",
                      gap: 1.2,
                      cursor: clientId ? "pointer" : "default",
                      transition: "transform 0.16s ease, border-color 0.16s ease, background 0.16s ease",
                      "&:hover": clientId ? {
                        transform: "translateY(-1px)",
                        borderColor: active ? "rgba(34,197,94,0.48)" : "rgba(56,189,248,0.32)",
                        background: active ? "rgba(34,197,94,0.12)" : "rgba(15,23,42,0.56)",
                      } : undefined,
                      "&:focus-visible": {
                        outline: "2px solid rgba(56,189,248,0.75)",
                        outlineOffset: 3,
                      },
                    }}
                  >
                    <Stack
                      direction="row"
                      spacing={0.75}
                      sx={{
                        alignItems: "center",
                        justifyContent: "space-between"
                      }}>
                      <Typography variant="caption" sx={{ color: MUTED, fontWeight: 900, lineHeight: 1.15 }}>
                        {label}
                      </Typography>
                      <Box sx={{ width: 8, height: 8, borderRadius: "50%", bgcolor: dotColor, flex: "0 0 auto" }} />
                    </Stack>
                    <Box>
                      <Typography sx={{ fontWeight: 950, color: active ? "#bbf7d0" : MUTED, lineHeight: 1.15 }}>
                        {stateLabel}
                      </Typography>
                      <Typography variant="body2" sx={{ color: MUTED, mt: 0.35, lineHeight: 1.25 }}>
                        {valueLabel}
                      </Typography>
                    </Box>
                  </Box>
                </Box>
              );
            })}
          </Box>
        </Grid>
      </Grid>
      <DateTimeEditDialog
        open={editDialogOpen}
        onClose={closeDayDialog}
        date={editDate}
        clientId={clientId}
        onSaved={handleDaySaved}
        organizationTimes={organizationTimes}
      />
    </DataPanel>
  );
}

function FirmwareUpdateControl({ client, clientOnline, showSnackbar, onStarted, otherUpdateInProgress = false }) {
  const { user } = useAuth();
  const isSuperadmin = user?.role === "superadmin";
  const firmware = client?.firmware || null;
  const [starting, setStarting] = React.useState(false);
  const [confirmation, setConfirmation] = React.useState(null);
  const supported = firmware?.supported === true;
  const inventory = firmwareInventoryView(client);
  const updateCount = inventory.count;
  const updateAvailable = firmware?.update_available === true && updateCount > 0;
  const requiresShutdown = firmware?.requires_shutdown === true;
  const inProgress = client?.pending_firmware_update === true || ["requested", "installing"].includes(String(client?.firmware_update_status || ""));
  const disabled = !isSuperadmin || clientOnline !== true || !supported || !updateAvailable || Boolean(firmware?.error) || firmware?.stale !== false || requiresShutdown || starting || inProgress || otherUpdateInProgress || client?.pending_os_update === true;

  const startFirmwareUpdate = async () => {
    if (disabled || !client?.id || confirmation?.clientId !== client.id || confirmation?.checkedAt !== firmware?.checked_at) return;
    setConfirmation(null);
    setStarting(true);
    try {
      const res = await requestFirmwareUpdate(client.id);
      showSnackbar?.({ message: res?.firmware_update_message || "Firmware-opdatering er sendt til klienten", severity: "success" });
      await onStarted?.({ optimistic: true });
    } catch (err) {
      showSnackbar?.({ message: `Fejl: ${err?.message || "Kunne ikke starte firmware-opdatering"}`, severity: "error" });
    } finally {
      setStarting(false);
    }
  };

  let statusText = inventory.label;
  let statusColor = inventory.level === "ok" ? "#22c55e" : inventory.level === "warn" ? "#fbbf24" : MUTED;
  if (firmware?.error) {
    statusText = `Firmware-statusfejl: ${firmware.error}`;
    statusColor = "#f87171";
  }
  if (inProgress) {
    statusText = client?.firmware_update_message || "Firmware-opdatering kører";
    statusColor = "#7dd3fc";
  } else if (client?.firmware_update_status === "error") {
    statusText = client?.firmware_update_error || client?.firmware_update_message || "Firmware-opdatering fejlede";
    statusColor = "#f87171";
  }

  const helper = requiresShutdown
    ? "Kræver fuld nedlukning og fysisk opstart; fjernopdatering er derfor blokeret."
    : !isSuperadmin
    ? "Kun superadministrator kan godkende firmwareopdateringer."
    : firmware?.requires_reboot
    ? "Opdateringen kræver genstart; ClientFlow styrer og verificerer reboot-grænsen."
    : "Firmware installeres kun efter superadministratorgodkendelse.";

  return (
    <Box sx={{ p: 1.15, borderRadius: 2, background: FIELD_BG, border: `1px solid ${BORDER}` }}>
      <UpdateSummary
        title="Firmware-opdatering"
        installedLabel="Registrerede enheder"
        installed={firmware?.stale === false && !firmware?.error && Array.isArray(firmware?.devices) ? firmware.devices.length : "Ukendt"}
        targetLabel="Tilgængelige opdateringer"
        target={updateCount === null ? "Ukendt" : updateCount}
        status={statusText}
        statusColor={updateAvailable && !disabled ? "#22c55e" : statusColor}
        helper={firmware?.checked_at ? "Kontrolleret: " + formatUpdateDateTime(firmware.checked_at) : null}
        action={isSuperadmin && <Button fullWidth size="medium" variant="contained" color="primary" startIcon={starting || inProgress ? <CircularProgress size={16} color="inherit" /> : <SystemUpdateAltIcon />} disabled={disabled} type="button" onClick={() => setConfirmation({clientId: client.id, checkedAt: firmware?.checked_at})} sx={{ borderRadius: 2, fontWeight: 850 }}>
          {starting || inProgress ? "Opdaterer firmware…" : "Installer firmwareopdateringer"}
        </Button>}
      />
      <Typography variant="caption" sx={{ color: MUTED, display: "block", mt: 0.75 }}>{helper}</Typography>
      {firmware?.stale === false && !firmware?.error && Array.isArray(firmware?.devices) && firmware.devices.length > 0 && (
        <Box component="details" sx={{ mt: 0.75 }}>
          <Box component="summary" sx={{ cursor: "pointer", color: MUTED, fontSize: "0.8rem" }}>Enheder og firmwareversioner</Box>
          {firmware.devices.slice(0,32).map((device, index) => <Typography key={device.device_id || index} variant="caption" sx={{ color: MUTED, display: "block" }}>{device.name}: {device.version || "ukendt"}{Array.isArray(device.available_versions) && device.available_versions.length ? ` → ${device.available_versions.join(", ")}` : ""}</Typography>)}
        </Box>
      )}
      <Dialog open={Boolean(confirmation)} onClose={() => setConfirmation(null)} fullWidth maxWidth="sm">
        <DialogTitle>Bekræft firmwareopdatering</DialogTitle>
        <DialogContent>
          <Alert severity="warning">Klient {client?.name || client?.id}: kioskbrowseren lukkes under installationen. Klienten kan genstarte. Undlad at afbryde strømmen.</Alert>
          {confirmation?.checkedAt !== firmware?.checked_at && <Alert severity="info" sx={{ mt: 1 }}>Status er ændret. Luk dialogen og kontrollér opdateringerne igen.</Alert>}
        </DialogContent>
        <DialogActions><Button onClick={() => setConfirmation(null)}>Annullér</Button><Button color="warning" variant="contained" disabled={disabled || confirmation?.clientId !== client?.id || confirmation?.checkedAt !== firmware?.checked_at} onClick={startFirmwareUpdate}>Installer firmware</Button></DialogActions>
      </Dialog>
    </Box>
  );
}

function SystemPanel({ client, uptime, lastSeen, clientOnline, showSnackbar, onUbuntuUpdateStarted, onDiagnosticsRefresh, clientflowDeployment, onClientflowDeploymentChange }) {
  return (
    <Grid container spacing={2}>
      <Grid
        size={{
          xs: 12,
          md: 5
        }}>
        <DataPanel title="Drift">
          <InfoRow label="Forbindelse" value={clientOnline === true ? "Online" : clientOnline === false ? "Offline" : "Ukendt"} color={clientOnline === true ? "#22c55e" : clientOnline === false ? "#f87171" : MUTED} />
          <InfoRow label="Oppetid" value={formatUptime(uptime ?? client?.uptime)} />
          <InfoRow label="Sidst set" value={formatDateTime(lastSeen || client?.presence?.status?.reported_at, true)} />
          <Box component="details" sx={{ mt: 1 }}>
            <Box component="summary" sx={{ cursor: "pointer", color: MUTED, fontSize: "0.8rem" }}>Tekniske driftsoplysninger</Box>
            <InfoRow label="Intern tilstand" value={client?.state || "ukendt"} />
            <InfoRow label="Tilføjet" value={formatDateTime(client?.created_at, true)} />
          </Box>
        </DataPanel>
      </Grid>
      <Grid
        size={{
          xs: 12,
          md: 7
        }}>
        <DataPanel
          title="Opdateringer"
          action={
            onDiagnosticsRefresh ? (
              <Tooltip title="Opdater data">
                <IconButton size="small" aria-label="Opdater diagnostik" onClick={onDiagnosticsRefresh} sx={{ color: MUTED }}>
                  <RefreshIcon sx={{ fontSize: 18 }} />
                </IconButton>
              </Tooltip>
            ) : null
          }
        >
          <Stack spacing={1.5}>
            {client?.update_maintenance?.schema_version === 1 &&
              client.update_maintenance.phase &&
              client.update_maintenance.phase !== "completed" && (
                <Alert
                  severity={["recovery_required", "rolled_back"].includes(client.update_maintenance.phase) ? "error" : "info"}
                  sx={{ mb: 0.5, border: "1px solid rgba(125,211,252,0.22)" }}
                >
                  <Typography variant="body2" fontWeight={800}>
                    {client.update_maintenance.action === "update_firmware" ? "Firmware" :
                      client.update_maintenance.action === "update_os" ? "Ubuntu" :
                      client.update_maintenance.action === "update_clientflow" ? "ClientFlow" : "System"}
                    {" · "}{client.update_maintenance.message || "Vedligeholdelsestilstand"}
                  </Typography>
                  <Typography variant="caption" sx={{ display: "block", mt: 0.4 }}>
                    {clientOnline === false
                      ? "Klienten er offline; denne status er senest rapporteret og ikke bekræftet aktuel. "
                      : client.update_maintenance.action === "update_clientflow"
                        ? "ClientFlows releasekontrol og rollback håndteres af den eksisterende controller. "
                        : "Kioskbrowseren er midlertidigt spærret under installationen. "}
                    
                  </Typography>
                </Alert>
              )}
            <ClientFlowUpdateControl
              key={client?.id}
              clientId={client?.id}
              clientOnline={clientOnline}
              clientVersion={client?.client_version}
              pendingOsUpdate={client?.pending_os_update}
              pendingFirmwareUpdate={client?.pending_firmware_update}
              showSnackbar={showSnackbar}
              onFinished={onDiagnosticsRefresh}
              deployment={clientflowDeployment}
              onDeploymentChange={onClientflowDeploymentChange}
            />
            <UbuntuUpdateControl
              client={client}
              clientOnline={clientOnline}
              showSnackbar={showSnackbar}
              onStarted={onUbuntuUpdateStarted}
              clientflowUpdateInProgress={CLIENTFLOW_DEPLOYMENT_ACTIVE_STATES.has(normalizeClientflowDeploymentState(clientflowDeployment?.state))}
            />
            <FirmwareUpdateControl
              client={client}
              clientOnline={clientOnline}
              showSnackbar={showSnackbar}
              onStarted={onDiagnosticsRefresh}
              otherUpdateInProgress={CLIENTFLOW_DEPLOYMENT_ACTIVE_STATES.has(normalizeClientflowDeploymentState(clientflowDeployment?.state))}
            />
          </Stack>
        </DataPanel>
      </Grid>
    </Grid>
  );
}

function NetworkPanel({ client, clientOnline }) {
  const level = networkStatusLevel(client);
  const message = networkStatusMessage(client);
  const current = clientOnline === true;
  const tone = current ? level === "ok" ? "#22c55e" : level === "error" ? "#f87171" : "#fbbf24" : MUTED;

  const activeRows = [
    ["Forbindelse", client?.active_network_type],
    ["IP-adresse", client?.active_network_ip],
    ["Interface", client?.active_network_interface],
  ];
  const technicalRows = [
    ["Statuskode", client?.network_status || "unknown"],
    ["MAC-adresse", client?.active_network_mac],
    ["Diagnostik opdateret", formatDateTime(client?.diagnostics_updated_at, true)],
  ];

  const adapterRows = [
    ["WLAN IP", client?.wifi_ip_address],
    ["WLAN MAC", client?.wifi_mac_address],
    ["LAN IP", client?.lan_ip_address],
    ["LAN MAC", client?.lan_mac_address],
  ];

  return (
    <Grid container spacing={2}>
      <Grid
        size={{
          xs: 12,
          md: 6
        }}>
        <DataPanel title="Aktiv forbindelse">
          <Typography fontWeight={850} sx={{ color: tone, mb: 0.75 }}>{current ? level === "ok" ? "Forbundet" : level === "error" ? "Ingen forbindelse" : "Ikke verificeret" : "Senest rapporteret · ikke aktuel"}</Typography>
          {(!current || level !== "ok") && <Typography variant="body2" sx={{ color: MUTED, mb: 1 }}>{message}</Typography>}
          {activeRows.map(([label, value]) => (
            <InfoRow key={label} label={label} value={normalize(value) || "ukendt"} copy={Boolean(normalize(value)) && label !== "Forbindelse"} />
          ))}
          <Box component="details" sx={{ mt: 1 }}>
            <Box component="summary" sx={{ cursor: "pointer", color: MUTED, fontSize: "0.8rem" }}>Tekniske netværksoplysninger</Box>
            {technicalRows.map(([label, value]) => (
              <InfoRow key={label} label={label} value={normalize(value) || "ukendt"} copy={label === "MAC-adresse" && Boolean(normalize(value))} />
            ))}
          </Box>
        </DataPanel>
      </Grid>
      <Grid
        size={{
          xs: 12,
          md: 6
        }}>
        <DataPanel title="Wi-Fi og LAN">
          {adapterRows.map(([label, value]) => (
            <InfoRow key={label} label={label} value={normalize(value) || "ukendt"} copy />
          ))}
        </DataPanel>
      </Grid>
    </Grid>
  );
}

function getOrganizationId(entity) {
  return entity?.organization_id ?? entity?.organizationId ?? "";
}

function getConfigFormFromClient(client) {
  return {
    name: client?.name || "",
    locality: client?.locality || "",
    kiosk_url: client?.kiosk_url || "",
    browser_refresh_interval_sec: String(client?.browser_refresh_interval_sec ?? 900),
    desktop_lockdown_enabled: client?.desktop_lockdown_enabled === true,
    organization_id: getOrganizationId(client) ? String(getOrganizationId(client)) : "",
  };
}

function ConfigurationGroup({ title, description }) {
  return <Box sx={{ gridColumn: "1 / -1", mt: 0.75, minWidth: 0 }}>
    <Typography component="h3" variant="subtitle1" sx={{ fontWeight: 850, color: TEXT }}>{title}</Typography>
    <Typography variant="body2" sx={{ color: MUTED }}>{description}</Typography>
  </Box>;
}

function ConfigurationSectionHeader({ title, dirty = false, readOnly = false }) {
  return <Stack direction="row" gap={1} alignItems="center" justifyContent="space-between" flexWrap="wrap" sx={{ mb: 1.5 }}>
    <Typography component="h4" variant="subtitle2" sx={{ color: TEXT, fontWeight: 900 }}>{title}</Typography>
    {dirty ? <Chip size="small" label="Ikke gemt" sx={compactDarkChipSx("warning")} /> :
      readOnly ? <Chip size="small" label="Læs" sx={compactDarkChipSx("neutral")} /> : null}
  </Stack>;
}

function ConfigurationPanel({ client, showSnackbar, onSaved, onRefresh, handleClientAction, clientOnline }) {
  const { user } = useAuth();
  const role = user?.role || "";
  const isSuperadmin = role === "superadmin";
  const canEditKioskUrlAndLocality = ["superadmin", "admin", "bruger"].includes(role);
  const canEditBrowserMaintenance = canEditKioskUrlAndLocality;
  const canEditClientName = isSuperadmin;
  const canChangeOrganization = isSuperadmin;
  const canViewSecuritySection = ["superadmin", "admin", "viewer"].includes(role);
  const canViewLocalManagementSection = isSuperadmin || role === "viewer";
  const { organizations, loading, error } = useOrganizationsList(canChangeOrganization);

  const initialForm = React.useMemo(() => getConfigFormFromClient(client), [client]);
  const [draft, setDraft] = React.useState({});
  const form = { ...initialForm, ...draft };
  const [savingDomain, setSavingDomain] = React.useState("");
  const [resetConfirmOpen, setResetConfirmOpen] = React.useState(false);
  const [resettingBrowser, setResettingBrowser] = React.useState(false);
  const [organizationConfirmOpen, setOrganizationConfirmOpen] = React.useState(false);
  const [lockdownConfirmTarget, setLockdownConfirmTarget] = React.useState(null);
  const [cfadminPassword, setCfadminPassword] = React.useState("");
  const [cfadminPasswordRepeat, setCfadminPasswordRepeat] = React.useState("");
  const [savingCfadminPassword, setSavingCfadminPassword] = React.useState(false);
  const [showPasswordFields, setShowPasswordFields] = React.useState(false);
  const closePasswordFields = () => {
    setShowPasswordFields(false);
    setCfadminPassword("");
    setCfadminPasswordRepeat("");
  };
  const [localManagementSnapshot, setLocalManagementSnapshot] = React.useState(() => pickLocalManagementFields(client));
  const [localManagementRefresh, setLocalManagementRefresh] = React.useState(false);
  const [localManagementReadError, setLocalManagementReadError] = React.useState("");
  const [configRefreshing, setConfigRefreshing] = React.useState(false);

  React.useEffect(() => {
    setLocalManagementSnapshot((prev) => ({ ...prev, ...pickLocalManagementFields(client) }));
  }, [client]);

  // Local-management lifecycle now arrives on the shared /chrome-status hot read.
  // The explicit endpoint below is only used by the operator-triggered status refresh.
  const refreshLocalManagement = React.useCallback(async () => {
    if (!client?.id) return null;
    setLocalManagementRefresh(true);
    setLocalManagementReadError("");
    try {
      const data = await apiGetClientLocalManagement(client.id);
      if (!["ready", "pending", "running", "success", "error"].includes(data?.status)) throw new Error("Ugyldig status");
      const next = pickLocalManagementFields(data, true);
      setLocalManagementSnapshot(next);
      return next;
    } catch {
      setLocalManagementReadError("Status kunne ikke opdateres. Senest viste oplysninger er ikke genverificeret.");
      return null;
    } finally {
      setLocalManagementRefresh(false);
    }
  }, [client?.id]);

  const localityDirty = String(form.locality || "").trim() !== String(initialForm.locality || "").trim();
  const identityDirty = String(form.name || "").trim() !== String(initialForm.name || "").trim();
  const kioskDirty = (
    String(form.kiosk_url || "").trim() !== String(initialForm.kiosk_url || "").trim() ||
    String(form.browser_refresh_interval_sec ?? "").trim() !== String(initialForm.browser_refresh_interval_sec ?? "").trim()
  );
  const organizationDirty = String(form.organization_id || "") !== String(initialForm.organization_id || "");
  const hasDraftChanges = localityDirty || identityDirty || kioskDirty || organizationDirty;
  const saving = Boolean(savingDomain);

  // Only edited fields are kept as drafts. Unedited domains always follow
  // canonical server data, even while another domain has unsaved changes.
  React.useEffect(() => {
    if (saving) return;
    setDraft((prev) => reconcileConfigurationDraft(prev, initialForm));
  }, [initialForm, draft, saving]);

  const setField = (field) => (event) => {
    const value = event.target.value;
    setDraft((prev) => editConfigurationDraft(prev, initialForm, field, value));
  };

  const notifySaved = React.useCallback(async (payload) => {
    // Submitted values may be trimmed by the write path. Retain them until
    // canonical data arrives, rather than reverting to an older snapshot.
    setDraft((prev) => {
      const next = { ...prev };
      for (const [field, value] of Object.entries(payload)) {
        if (Object.hasOwn(prev, field)) next[field] = value == null ? "" : String(value);
      }
      return next;
    });
    try {
      await onSaved?.(payload);
    } catch {
      // The domain mutation has already succeeded. A refresh failure must not
      // be reported as if the write itself failed. Header/manual refresh can retry.
    }
  }, [onSaved]);

  const saveLocality = async () => {
    if (!client?.id || saving || !localityDirty || !canEditKioskUrlAndLocality) return;
    const locality = String(form.locality || "").trim();
    setSavingDomain("locality");
    try {
      await apiUpdateClient(client.id, { locality });
      showSnackbar?.({ message: "Lokation gemt", severity: "success" });
      await notifySaved({ locality });
    } catch (err) {
      showSnackbar?.({ message: `Fejl: ${err?.message || "Kunne ikke gemme lokation"}`, severity: "error" });
    } finally {
      setSavingDomain("");
    }
  };

  const saveClientIdentity = async () => {
    if (!client?.id || saving || !identityDirty || !canEditClientName) return;
    const name = String(form.name || "").trim();
    if (!name) {
      showSnackbar?.({ message: "Fejl: Klientnavn må ikke være tomt", severity: "error" });
      return;
    }
    setSavingDomain("identity");
    try {
      const response = await apiRequestLocalHostnameChange(client.id, name);
      setLocalManagementSnapshot(pickLocalManagementFields(response, true));
      showSnackbar?.({ message: "Nyt klientnavn er sendt til klienten", severity: "success" });
      await notifySaved({ name });
    } catch (err) {
      showSnackbar?.({ message: `Fejl: ${err?.message || "Kunne ikke ændre klientnavn"}`, severity: "error" });
    } finally {
      setSavingDomain("");
    }
  };

  const buildKioskPayload = () => {
    const kioskUrl = String(form.kiosk_url || "").trim();
    const refreshRaw = String(form.browser_refresh_interval_sec ?? "").trim();
    if (!isCanonicalKioskUrl(kioskUrl)) {
      throw new Error("Kiosk URL skal bruge HTTPS. HTTP er kun tilladt til localhost eller 127.0.0.1.");
    }
    if (!/^\d+$/.test(refreshRaw)) {
      throw new Error("Browser refresh-interval skal være et helt antal sekunder.");
    }
    const refreshSeconds = Number(refreshRaw);
    if (refreshSeconds !== 0 && (refreshSeconds < 60 || refreshSeconds > 86400)) {
      throw new Error("Browser refresh-interval skal være 0 eller mellem 60 og 86400 sekunder.");
    }
    return { kiosk_url: kioskUrl, browser_refresh_interval_sec: refreshSeconds };
  };

  const saveKioskDisplay = async () => {
    if (!client?.id || saving || !kioskDirty || !canEditKioskUrlAndLocality) return;
    let payload;
    try {
      payload = buildKioskPayload();
    } catch (err) {
      showSnackbar?.({ message: `Fejl: ${err?.message || "Ugyldig kioskvisning"}`, severity: "error" });
      return;
    }
    setSavingDomain("kiosk");
    try {
      await apiUpdateClient(client.id, payload);
      showSnackbar?.({ message: "Kioskvisning gemt", severity: "success" });
      await notifySaved(payload);
    } catch (err) {
      showSnackbar?.({ message: `Fejl: ${err?.message || "Kunne ikke gemme kioskvisning"}`, severity: "error" });
    } finally {
      setSavingDomain("");
    }
  };

  const requestOrganizationChange = () => {
    if (!client?.id || saving || loading || error || !organizationDirty || !canChangeOrganization) return;
    if (typeof document !== "undefined" && document.activeElement instanceof HTMLElement) document.activeElement.blur();
    setOrganizationConfirmOpen(true);
  };

  const confirmOrganizationChange = async () => {
    if (!client?.id || saving || loading || error || !organizationDirty || !canChangeOrganization) return;
    const raw = form.organization_id || null;
    const organizationId = raw && /^\d+$/.test(String(raw)) ? Number(raw) : raw;
    setSavingDomain("organization");
    try {
      await apiChangeClientOrganization(client.id, {
        organization_id: organizationId,
        apply_organization_standard_times: true,
        preserve_manual_times: true,
      });
      setOrganizationConfirmOpen(false);
      showSnackbar?.({ message: "Klienten er flyttet. Organisationens standardtider er anvendt på eksisterende tændte dage.", severity: "success" });
      await notifySaved({ organization_id: organizationId });
    } catch (err) {
      showSnackbar?.({ message: `Fejl: ${err?.message || "Kunne ikke flytte klienten"}`, severity: "error" });
    } finally {
      setSavingDomain("");
    }
  };

  const requestLockdownChange = (event) => {
    if (!isSuperadmin || saving) return;
    if (typeof document !== "undefined" && document.activeElement instanceof HTMLElement) document.activeElement.blur();
    setLockdownConfirmTarget(Boolean(event.target.checked));
  };

  const confirmLockdownChange = async () => {
    if (!client?.id || saving || !isSuperadmin || lockdownConfirmTarget === null) return;
    const desktopLockdownEnabled = Boolean(lockdownConfirmTarget);
    setSavingDomain("lockdown");
    try {
      await apiUpdateClient(client.id, { desktop_lockdown_enabled: desktopLockdownEnabled });
      setLockdownConfirmTarget(null);
      showSnackbar?.({
        message: desktopLockdownEnabled ? "Kiosk lockdown er bestilt og afventer klienten" : "Deaktivering af kiosk lockdown er bestilt og afventer klienten",
        severity: "success",
      });
      await notifySaved({ desktop_lockdown_enabled: desktopLockdownEnabled });
    } catch (err) {
      showSnackbar?.({ message: `Fejl: ${err?.message || "Kunne ikke ændre kiosk lockdown"}`, severity: "error" });
    } finally {
      setSavingDomain("");
    }
  };

  const canResetBrowser = canEditBrowserMaintenance && !!handleClientAction && clientOnline === true && !resettingBrowser && !saving;

  const openResetBrowserDialog = () => {
    if (typeof document !== "undefined" && document.activeElement instanceof HTMLElement) document.activeElement.blur();
    setResetConfirmOpen(true);
  };

  const resetBrowser = async () => {
    if (!canResetBrowser) return;
    setResettingBrowser(true);
    try {
      setResetConfirmOpen(false);
      await handleClientAction("reset_browser");
      showSnackbar?.({ message: "Nulstilling af browser er sendt til klienten", severity: "success" });
    } catch (err) {
      showSnackbar?.({ message: `Fejl: ${err?.message || "Kunne ikke nulstille browser"}`, severity: "error" });
    } finally {
      setResettingBrowser(false);
    }
  };

  const saveCfadminPassword = async () => {
    if (!client?.id || !isSuperadmin || localManagementBusy || saving || savingCfadminPassword) return;
    if (!cfadminPassword) {
      showSnackbar?.({ message: "Indtast en ny cfadmin-adgangskode", severity: "warning" });
      return;
    }
    if (cfadminPassword !== cfadminPasswordRepeat) {
      showSnackbar?.({ message: "Adgangskoderne matcher ikke", severity: "warning" });
      return;
    }

    setSavingCfadminPassword(true);
    try {
      const response = await apiRequestCfadminPasswordChange(client.id, cfadminPassword);
      setLocalManagementSnapshot(pickLocalManagementFields(response, true));
      setCfadminPassword("");
      setCfadminPasswordRepeat("");
      showSnackbar?.({ message: "Ændring af cfadmin-adgangskode er sendt til klienten", severity: "success" });
      setShowPasswordFields(false);
      // The command is already accepted; a read failure is not a write failure.
      try { await onRefresh?.(); } catch {}
      try { await refreshLocalManagement(); } catch {}
    } catch (err) {
      showSnackbar?.({ message: `Fejl: ${err?.message || "Kunne ikke sende cfadmin-adgangskode"}`, severity: "error" });
    } finally {
      setSavingCfadminPassword(false);
    }
  };

  const refreshConfigNow = async () => {
    if (typeof onRefresh !== "function" || saving || configRefreshing || hasDraftChanges) return;
    setConfigRefreshing(true);
    try {
      await onRefresh();
    } catch {
      showSnackbar?.({ message: "Konfigurationen kunne ikke opdateres", severity: "warning" });
    } finally {
      setConfigRefreshing(false);
    }
  };

  const resetDomain = (fields) => {
    setDraft((prev) => {
      const next = { ...prev };
      fields.forEach((field) => delete next[field]);
      return next;
    });
  };

  const localManagementStatus = normalizeLocalManagementStatus(localManagementSnapshot.status);
  const localManagementMeta = getLocalManagementMeta(localManagementStatus);
  const localManagementActionLabel = getLocalManagementActionLabel(localManagementSnapshot.action);
  const localManagementMessage = localManagementSnapshot.message || localManagementSnapshot.error || "Ingen verificeret status for lokal klienthandling";
  const localManagementBusy = localManagementStatus === "pending" || localManagementStatus === "running";
  const localManagementNeedsAttention = localManagementBusy || localManagementStatus === "error";
  const cfadminPasswordsMismatch = !!cfadminPasswordRepeat && cfadminPassword !== cfadminPasswordRepeat;
  const lockdownStatus = String(client?.desktop_lockdown_status || "").toLowerCase();
  const lockdownDesired = client?.desktop_lockdown_enabled === true;
  const lockdownPending = ["pending", "applying", "rolling_back"].includes(lockdownStatus);
  const lockdownDrifted = lockdownStatus === "drifted";
  const lockdownApplied = lockdownStatus === "applied";
  const lockdownDisabled = lockdownStatus === "disabled";
  const lockdownConfirmed = lockdownApplied || lockdownDisabled;

  const textFieldSx = {
    "& .MuiInputBase-root": { color: TEXT, background: "rgba(2,6,23,0.48)", borderRadius: 1.5 },
    "& .MuiInputLabel-root": { color: MUTED },
    "& .MuiOutlinedInput-notchedOutline": { borderColor: "rgba(148,163,184,0.38)" },
    "&:hover .MuiOutlinedInput-notchedOutline": { borderColor: "rgba(125,211,252,0.56)" },
    "& .Mui-focused .MuiOutlinedInput-notchedOutline": { borderColor: "#7dd3fc" },
    "& .MuiSelect-icon": { color: MUTED },
  };
  const sectionSx = { minWidth: 0, p: { xs: 1.5, sm: 2 }, borderRadius: 2, background: "rgba(15,23,42,0.72)", border: "1px solid rgba(148,163,184,0.24)", height: "100%", boxSizing: "border-box" };
  const actionRowSx = { mt: 1.5, display: "flex", gap: 1, flexWrap: "wrap", alignItems: "center", "& .MuiButton-root": { minHeight: 40, flex: { xs: "1 1 100%", sm: "0 0 auto" } } };

  return (
    <>
      <DataPanel
        title="Konfiguration"
        description="Klientens identitet, kiosk og sikkerhed. Hver sektion gemmes separat."
        action={onRefresh ? (
          <Button size="small" variant="outlined" startIcon={<RefreshIcon />} onClick={refreshConfigNow} loading={configRefreshing} disabled={saving || configRefreshing || hasDraftChanges} sx={{ borderRadius: 999, color: TEXT, borderColor: BORDER }}>
            Opdater
          </Button>
        ) : null}
      >
        {error && <Alert severity="warning" sx={{ mb: 1.5 }}>{error}</Alert>}
        <Box sx={{ display: "grid", gridTemplateColumns: { xs: "minmax(0, 1fr)", lg: "repeat(2, minmax(0, 1fr))" }, gap: 2, alignItems: "stretch" }}>
          {hasDraftChanges && <Alert severity="info" sx={{ gridColumn: "1 / -1" }}>Du har ikke-gemte ændringer i de markerede sektioner.</Alert>}
          <ConfigurationGroup title="Identitet og tilknytning" description="Navn, fysisk lokation og organisatorisk tilhørsforhold." />
          <Box sx={sectionSx}>
            <ConfigurationSectionHeader title="Stamdata" dirty={localityDirty} readOnly={!canEditKioskUrlAndLocality} />

            <TextField size="small" fullWidth label="Lokation" value={form.locality} onChange={setField("locality")} disabled={saving || !canEditKioskUrlAndLocality} helperText="Valgfri tekst, fx lokale, afdeling eller adresse." sx={textFieldSx} />
            {canEditKioskUrlAndLocality && (
              <Box sx={actionRowSx}>
                <Button size="small" variant="contained" type="button" onClick={saveLocality} disabled={saving || !localityDirty} startIcon={savingDomain === "locality" ? <CircularProgress size={16} color="inherit" /> : <SaveIcon />} sx={{ borderRadius: 2, fontWeight: 900 }}>
                  {savingDomain === "locality" ? "Gemmer…" : "Gem stamdata"}
                </Button>
                {localityDirty && <Button size="small" variant="outlined" type="button" onClick={() => resetDomain(["locality"])} disabled={saving} sx={{ borderRadius: 2, fontWeight: 900 }}>Fortryd</Button>}
              </Box>
            )}
          </Box>

          <Box sx={sectionSx}>
            <ConfigurationSectionHeader title="Klientidentitet" dirty={identityDirty} readOnly={!canEditClientName} />

            <TextField size="small" fullWidth label="Klientnavn" value={form.name} onChange={setField("name")} disabled={saving || !canEditClientName || localManagementBusy} helperText={canEditClientName ? "Mellemrum er tilladt. Linux-hostname dannes automatisk." : "Kun superadministrator kan ændre klientnavn"} sx={textFieldSx} />
            {canEditClientName && (
              <Box sx={actionRowSx}>
                <Button size="small" variant="contained" type="button" onClick={saveClientIdentity} disabled={saving || localManagementBusy || !identityDirty} startIcon={savingDomain === "identity" ? <CircularProgress size={16} color="inherit" /> : <SaveIcon />} sx={{ borderRadius: 2, fontWeight: 900 }}>
                  {savingDomain === "identity" ? "Sender…" : "Skift klientnavn"}
                </Button>
                {identityDirty && <Button size="small" variant="outlined" type="button" onClick={() => resetDomain(["name"])} disabled={saving} sx={{ borderRadius: 2, fontWeight: 900 }}>Fortryd</Button>}
              </Box>
            )}
          </Box>

          {canChangeOrganization && (
            <Box sx={sectionSx}>
              <ConfigurationSectionHeader title="Organisation" dirty={organizationDirty} />

              <TextField size="small" select fullWidth label="Organisation" value={form.organization_id || ""} onChange={setField("organization_id")} disabled={loading || saving || Boolean(error)} helperText="Standardtider kan ændres ved flytning." sx={textFieldSx}>
                <MenuItem value=""><em>Ingen organisation</em></MenuItem>
                {loading && <MenuItem value="" disabled>Henter organisationer…</MenuItem>}
                {organizations.map((organization) => <MenuItem key={organization.id} value={String(organization.id)}>{organization.name}</MenuItem>)}
              </TextField>
              <Box sx={actionRowSx}>
                <Button size="small" variant="contained" type="button" onClick={requestOrganizationChange} disabled={saving || loading || Boolean(error) || !organizationDirty} sx={{ borderRadius: 2, fontWeight: 900 }}>Flyt organisation</Button>
                {organizationDirty && <Button size="small" variant="outlined" type="button" onClick={() => resetDomain(["organization_id"])} disabled={saving} sx={{ borderRadius: 2, fontWeight: 900 }}>Fortryd</Button>}
              </Box>
            </Box>
          )}

          <ConfigurationGroup title="Kiosk og browser" description="Visning, automatisk genindlæsning og særskilt browservedligeholdelse." />
          <Box sx={sectionSx}>
            <ConfigurationSectionHeader title="Kioskvisning" dirty={kioskDirty} readOnly={!canEditKioskUrlAndLocality} />

            <Grid container spacing={1.25}>
              <Grid size={12}>
                <TextField size="small" fullWidth label="Kiosk URL" value={form.kiosk_url} onChange={setField("kiosk_url")} disabled={saving || !canEditKioskUrlAndLocality} helperText={canEditKioskUrlAndLocality ? "Domæne uden scheme normaliseres til HTTPS. HTTP er kun tilladt til localhost eller 127.0.0.1." : "Du har kun læseadgang til kiosk URL"} sx={textFieldSx} />
              </Grid>
              <Grid size={12}>
                <TextField size="small" fullWidth type="number" label="Automatisk browser refresh (sek.)" value={form.browser_refresh_interval_sec} onChange={setField("browser_refresh_interval_sec")} disabled={saving || !canEditBrowserMaintenance} inputProps={{ min: 0, max: 86400, step: 1 }} helperText={canEditBrowserMaintenance ? "0 = slået fra. Ellers 60–86400 sekunder." : "Du har kun læseadgang til browser refresh"} sx={textFieldSx} />
              </Grid>
            </Grid>
            {canEditKioskUrlAndLocality && (
              <Box sx={actionRowSx}>
                <Button size="small" variant="contained" type="button" onClick={saveKioskDisplay} disabled={saving || !kioskDirty} startIcon={savingDomain === "kiosk" ? <CircularProgress size={16} color="inherit" /> : <SaveIcon />} sx={{ borderRadius: 2, fontWeight: 900 }}>
                  {savingDomain === "kiosk" ? "Gemmer…" : "Gem kioskvisning"}
                </Button>
                {kioskDirty && <Button size="small" variant="outlined" type="button" onClick={() => resetDomain(["kiosk_url", "browser_refresh_interval_sec"])} disabled={saving} sx={{ borderRadius: 2, fontWeight: 900 }}>Fortryd</Button>}
              </Box>
            )}
          </Box>

          {canEditBrowserMaintenance && <Box sx={sectionSx}>
            <ConfigurationSectionHeader title="Browservedligeholdelse" />
            <Typography variant="body2" sx={{ color: MUTED, mb: 1.5 }}>Nulstilling rydder browserprofil, cookies og cache. Brug kun handlingen ved fejl i kioskvisningen eller login.</Typography>
            <Box sx={actionRowSx}>
              <Button variant="outlined" color="warning" startIcon={resettingBrowser ? <CircularProgress size={16} color="inherit" /> : <DeleteSweepIcon />} type="button" onClick={openResetBrowserDialog} disabled={!canResetBrowser} sx={{ borderRadius: 2, fontWeight: 850 }}>
                {resettingBrowser ? "Nulstiller…" : "Nulstil browser"}
              </Button>
            </Box>
            {!canResetBrowser && <Typography variant="caption" sx={{ display: "block", mt: 1, color: MUTED }}>Kræver online klient og tilgængelig handling.</Typography>}
          </Box>}

          {(canViewSecuritySection || canViewLocalManagementSection) && <ConfigurationGroup title="Sikkerhed og lokal administration" description="Beskyttelse af kioskbrugeren og status for lokale klienthandlinger." />}
          {canViewSecuritySection && (
            <Box sx={sectionSx}>
              <ConfigurationSectionHeader title="Kiosk lockdown" readOnly={!isSuperadmin} />

              <Box sx={{ p: 1.2, borderRadius: 2, background: FIELD_BG, border: `1px solid ${BORDER}` }}>
                <Stack direction={{ xs: "column", sm: "row" }} spacing={1.2} sx={{ alignItems: { xs: "flex-start", sm: "center" }, justifyContent: "space-between" }}>
                  <Box>
                    <FormControlLabel control={<Switch checked={lockdownDesired} onChange={requestLockdownChange} disabled={saving || !isSuperadmin || lockdownPending} />} label="Kiosk lockdown" sx={{ color: TEXT, m: 0 }} />
                    <Typography variant="caption" sx={{ color: MUTED, display: "block", mt: 0.4 }}>
                      {lockdownStatus === "applied"
                        ? "Aktiv og verificeret på kiosk-brugeren"
                        : lockdownDrifted
                          ? `Policy-drift opdaget: ${client?.desktop_lockdown_message || "klienten genanvender lockdown"}`
                        : lockdownStatus === "error"
                          ? `Fejl: ${client?.desktop_lockdown_message || "ukendt fejl"}`
                          : lockdownPending
                            ? `${lockdownDesired ? "Aktivering" : "Deaktivering"} afventer eller anvendes af klienten`
                            : lockdownDesired
                              ? "Ønsket Til – afventer klientstatus"
                              : lockdownDisabled ? "Deaktiveret – cfadmin påvirkes ikke" : "Ønsket Fra – endnu ikke verificeret"}
                    </Typography>
                  </Box>
                  <Chip
                    size="small"
                    label={lockdownStatus === "error" ? "Fejl" : lockdownDrifted ? "Drift opdaget" : lockdownPending ? "Afventer klient" : lockdownApplied ? "Aktiv" : lockdownDisabled ? "Fra" : "Ikke bekræftet"}
                    sx={compactDarkChipSx(lockdownStatus === "error" ? "error" : (lockdownPending || lockdownDrifted || !lockdownConfirmed) ? "warning" : lockdownApplied ? "success" : "neutral")}
                  />
                </Stack>
              </Box>

            </Box>
          )}

          {isSuperadmin && (
                <Box sx={sectionSx}>
                  <ConfigurationSectionHeader title="Lokal administrator" />
                  <Typography variant="body2" sx={{ color: MUTED, mb: 1.5 }}>Skift adgangskode for cfadmin. Ændringen sendes som en separat klienthandling.</Typography>
                  <Button variant="outlined" size="small" aria-expanded={showPasswordFields} disabled={savingCfadminPassword}
                    onClick={() => showPasswordFields ? closePasswordFields() : setShowPasswordFields(true)}>
                    {showPasswordFields ? "Annullér adgangskodeændring" : "Skift cfadmin-adgangskode"}
                  </Button>
                  {showPasswordFields && <Grid container spacing={1.25} sx={{ mt: 1 }}>
                  <Grid size={12}><TextField size="small" fullWidth label="Ny cfadmin-adgangskode" type="password" value={cfadminPassword} onChange={(event) => setCfadminPassword(event.target.value)} disabled={savingCfadminPassword || localManagementBusy} autoComplete="new-password" helperText="Min. 8 tegn med stort bogstav, lille bogstav og tal" sx={textFieldSx} /></Grid>
                  <Grid size={12}><TextField size="small" fullWidth label="Gentag adgangskode" type="password" value={cfadminPasswordRepeat} onChange={(event) => setCfadminPasswordRepeat(event.target.value)} disabled={savingCfadminPassword || localManagementBusy} error={cfadminPasswordsMismatch} autoComplete="new-password" helperText={cfadminPasswordsMismatch ? "Adgangskoderne matcher ikke" : " "} sx={textFieldSx} /></Grid>
                  <Grid sx={{ display: "flex", alignItems: "flex-start" }} size={12}>
                    <Button fullWidth variant="contained" type="button" onClick={saveCfadminPassword} disabled={saving || savingCfadminPassword || localManagementBusy || !cfadminPassword || !cfadminPasswordRepeat || cfadminPasswordsMismatch} startIcon={savingCfadminPassword ? <CircularProgress size={16} color="inherit" /> : <SaveIcon />} sx={{ borderRadius: 2, fontWeight: 900, minHeight: 40 }}>
                      {savingCfadminPassword ? "Sender…" : "Skift"}
                    </Button>
                  </Grid>
                </Grid>}
                </Box>
          )}

          {canViewLocalManagementSection && (
            <Box sx={{ gridColumn: "1 / -1", p: 1.5, borderRadius: 2, background: FIELD_BG, border: `1px solid ${BORDER}` }}>
              <Stack direction="row" spacing={1} useFlexGap sx={{ alignItems: "center", justifyContent: "space-between", flexWrap: "wrap" }}>
                <Box sx={{ minWidth: 0 }}>
                  <Typography variant="caption" sx={{ color: MUTED, fontWeight: 900, textTransform: "uppercase", letterSpacing: 0.45 }}>Seneste lokale klienthandling</Typography>
                  <Typography sx={{ color: TEXT, fontWeight: 950, lineHeight: 1.2 }}>{localManagementActionLabel}</Typography>
                </Box>
                <Stack direction="row" spacing={1} useFlexGap sx={{ alignItems: "center", flexWrap: "wrap" }}>
                  <Chip size="small" label={localManagementReadError ? "Ikke genverificeret" : localManagementMeta.label} sx={compactDarkChipSx(localManagementReadError ? "warning" : localManagementMeta.color)} />
                  {localManagementBusy && <CircularProgress size={18} />}
                  <Button size="small" type="button" variant="outlined" onClick={refreshLocalManagement} loading={localManagementRefresh} disabled={!client?.id || localManagementRefresh} sx={{ borderRadius: 999, color: TEXT, borderColor: BORDER, fontWeight: 900 }}>Opdater status</Button>
                </Stack>
              </Stack>
              {localManagementReadError && <Alert severity="warning" sx={{ mt: 1 }}>{localManagementReadError}</Alert>}
              {localManagementNeedsAttention && <Alert severity={localManagementStatus === "error" ? "error" : "info"} sx={{ mt: 1 }}>
                {localManagementMessage}
              </Alert>}
              <Box component="details" sx={{ mt: 1, color: MUTED }}>
                <Box component="summary" sx={{ cursor: "pointer", fontSize: "0.8rem" }}>Detaljer om lokal handling</Box>
                {!localManagementNeedsAttention && <Typography variant="caption" sx={{ display: "block", mt: 0.9 }}>{localManagementMessage}</Typography>}
              {localManagementSnapshot.desired_hostname && <Typography variant="caption" sx={{ color: MUTED, display: "block", mt: 0.35 }}>Nyt klientnavn/hostname: {localManagementSnapshot.desired_hostname}</Typography>}
              {(localManagementSnapshot.requested_at || localManagementSnapshot.started_at || localManagementSnapshot.finished_at) && (
                <Typography variant="caption" sx={{ color: MUTED, display: "block", mt: 0.35 }}>
                  {localManagementSnapshot.requested_at ? `Sendt: ${formatDateTime(localManagementSnapshot.requested_at, true)}` : ""}
                  {localManagementSnapshot.started_at ? ` · Startet: ${formatDateTime(localManagementSnapshot.started_at, true)}` : ""}
                  {localManagementSnapshot.finished_at ? ` · Afsluttet: ${formatDateTime(localManagementSnapshot.finished_at, true)}` : ""}
                </Typography>
              )}
              </Box>
            </Box>
          )}
        </Box>
      </DataPanel>

      <Dialog open={organizationConfirmOpen} onClose={() => !saving && setOrganizationConfirmOpen(false)} maxWidth="xs" fullWidth disableRestoreFocus>
        <DialogTitle>Flyt klient til anden organisation?</DialogTitle>
        <DialogContent>
          <Alert severity="warning" sx={{ mb: 1.5 }}>Organisationens standardtider anvendes på eksisterende tændte dage. Manuelle tider bevares.</Alert>
          <Typography variant="body2" sx={{ color: "text.secondary" }}>Denne handling gemmes separat fra øvrig klientkonfiguration.</Typography>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setOrganizationConfirmOpen(false)} disabled={saving}>Annullér</Button>
          <Button onClick={confirmOrganizationChange} variant="contained" disabled={saving || loading || Boolean(error) || !organizationDirty}>{savingDomain === "organization" ? "Flytter…" : "Ja, flyt klient"}</Button>
        </DialogActions>
      </Dialog>

      <Dialog open={lockdownConfirmTarget !== null} onClose={() => !saving && setLockdownConfirmTarget(null)} maxWidth="xs" fullWidth disableRestoreFocus>
        <DialogTitle>{lockdownConfirmTarget ? "Aktivér kiosk lockdown?" : "Deaktivér kiosk lockdown?"}</DialogTitle>
        <DialogContent>
          <Alert severity={lockdownConfirmTarget ? "warning" : "info"} sx={{ mb: 1.5 }}>
            {lockdownConfirmTarget
              ? "Dette begrænser lokale system- og administrationsfunktioner for kioskbrugeren. cfadmin påvirkes ikke."
              : "Dette fjerner kioskbrugerens lockdown-begrænsninger. cfadmin påvirkes ikke."}
          </Alert>
          <Typography variant="body2" sx={{ color: "text.secondary" }}>Ændringen sendes som desired state og vises som afventende, indtil klienten har anvendt den.</Typography>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setLockdownConfirmTarget(null)} disabled={saving}>Annullér</Button>
          <Button onClick={confirmLockdownChange} color={lockdownConfirmTarget ? "warning" : "primary"} variant="contained" disabled={saving}>
            {savingDomain === "lockdown" ? "Sender…" : lockdownConfirmTarget ? "Ja, aktivér" : "Ja, deaktivér"}
          </Button>
        </DialogActions>
      </Dialog>

      <Dialog open={resetConfirmOpen} onClose={() => !resettingBrowser && setResetConfirmOpen(false)} maxWidth="xs" fullWidth disableRestoreFocus>
        <DialogTitle>Nulstil kiosk-browser?</DialogTitle>
        <DialogContent>
          <Alert severity="warning" sx={{ mb: 1.5 }}>Chrome lukkes, browserprofil/cookies/cache ryddes, og kiosk-browseren startes igen efter countdown.</Alert>
          <Typography variant="body2" sx={{ color: "text.secondary" }}>Brug handlingen når siden hænger, login/cookies er gået i stykker, eller browseren skal starte helt rent.</Typography>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setResetConfirmOpen(false)} disabled={resettingBrowser}>Annullér</Button>
          <Button onClick={resetBrowser} color="warning" variant="contained" disabled={!canResetBrowser}>{resettingBrowser ? "Nulstiller…" : "Ja, nulstil browser"}</Button>
        </DialogActions>
      </Dialog>
    </>
  );
}

function DiagnosticsPanel({ client, onRefresh }) {
  // Mounted only on the Diagnostics tab. No parallel full-client read, no
  // viewer heartbeat/start, no requests while the browser is hidden.
  const [mediaRead, setMediaRead] = React.useState(null);
  const [mediaRefresh, setMediaRefresh] = React.useState(0);
  React.useEffect(() => {
    if (!client?.id) return undefined;
    let disposed = false;
    let controller = null;
    let timer = null;
    setMediaRead(null);
    const load = async () => {
      if (disposed || document.visibilityState === "hidden" || controller) return;
      controller = new AbortController();
      try {
        const { data } = await apiClient.get(`/api/clients/${encodeURIComponent(client.id)}/livestream-diagnostics`, { signal: controller.signal });
        if (!disposed && !controller.signal.aborted) {
          if (data?.client_id !== client.id || typeof data?.generation_current !== "boolean" ||
              typeof data?.media_recent !== "boolean") throw new Error("Ugyldig Livestream-diagnostik");
          setMediaRead({ clientId: client.id, data });
        }
      } catch {
        if (!disposed && !controller.signal.aborted) setMediaRead({ clientId: client.id, error: true });
      } finally {
        controller = null;
        if (!disposed && document.visibilityState !== "hidden") timer = window.setTimeout(load, 30_000);
      }
    };
    const visibility = () => {
      window.clearTimeout(timer);
      if (document.visibilityState === "hidden") {
        controller?.abort();
        setMediaRead(null);
      } else if (!controller) load();
    };
    document.addEventListener("visibilitychange", visibility);
    load();
    return () => {
      disposed = true;
      controller?.abort();
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", visibility);
    };
  }, [client?.id, mediaRefresh]);
  const media = mediaRead?.clientId === client?.id ? mediaRead.data : null;
  const mediaView = livestreamDiagnosticsView(media);
  const mediaError = mediaRead?.clientId === client?.id && mediaRead.error;
  const refreshDiagnostics = () => {
    setMediaRefresh((value) => value + 1);
    onRefresh?.();
  };
  const hasDiagnosticValue = (value) => value !== null && value !== undefined && String(value).trim() !== "";

  const formatDiagnosticValue = (value, fallback = "ukendt") => {
    if (!hasDiagnosticValue(value)) return fallback;
    if (typeof value === "boolean") return value ? "Ja" : "Nej";
    if (Array.isArray(value)) return value.length ? value.join(", ") : fallback;
    if (typeof value === "object") return JSON.stringify(value);
    return String(value);
  };

  const formatDiagnosticBoolean = (value, fallback = "ukendt") => {
    if (value === null || value === undefined || value === "") return fallback;
    return value ? "Ja" : "Nej";
  };

  const formatDiagnosticDate = (value) => hasDiagnosticValue(value) ? formatDateTime(value, true) : "ukendt";

  const formatResolution = (width, height) => (
    hasDiagnosticValue(width) && hasDiagnosticValue(height) ? `${width}×${height}` : "ukendt"
  );

  const formatRefreshRate = (value) => {
    if (!hasDiagnosticValue(value)) return "ukendt";
    const n = Number.parseFloat(String(value));
    return Number.isFinite(n) ? `${n.toFixed(2).replace(/\.00$/, "")} Hz` : String(value);
  };

  const formatClockDrift = (value) => {
    if (!hasDiagnosticValue(value)) return "ukendt";
    const seconds = Number.parseFloat(String(value));
    if (!Number.isFinite(seconds)) return String(value);
    return `${seconds.toFixed(seconds >= 10 ? 1 : 2).replace(/\.00$/, "")} sek.`;
  };

  const summarizeDetectedDisplays = (outputs) => {
    if (!Array.isArray(outputs) || outputs.length === 0) return "Ingen fundne outputs";
    return outputs
      .filter((output) => output && output.connected !== false)
      .slice(0, 4)
      .map((output) => {
        const name = output.output || output.name || "output";
        const mode = output.width && output.height ? `${output.width}×${output.height}` : "ukendt";
        const refresh = output.refresh_rate ? ` @ ${output.refresh_rate}Hz` : "";
        const modesCount = Array.isArray(output.modes) ? ` · ${output.modes.length} modes` : "";
        return `${name}: ${mode}${refresh}${modesCount}`;
      })
      .join(" | ") || "Ingen aktive outputs";
  };

  const formatUpdateCount = (value) => {
    const count = Number.parseInt(String(value ?? ""), 10);
    if (!Number.isFinite(count) || count < 0) return "ukendt";
    return count === 0 ? "Ingen" : `${count} pakke(r)`;
  };

  const levelColors = {
    ok: "#22c55e",
    info: "#38bdf8",
    warn: "#fbbf24",
    error: "#f87171",
    neutral: MUTED,
  };

  const levelBackgrounds = {
    ok: "rgba(34,197,94,0.10)",
    info: "rgba(56,189,248,0.10)",
    warn: "rgba(251,191,36,0.10)",
    error: "rgba(248,113,113,0.10)",
    neutral: "rgba(148,163,184,0.08)",
  };

  const normalizeText = (value) => String(value || "").trim().toLowerCase();
  const statusText = (value, fallback = "ukendt") => formatDiagnosticValue(value, fallback);
  const onlineValue = client?.presence?.is_online;
  const isOnline = onlineValue === true;
  const networkLevel = networkStatusLevel(client);
  const networkMessage = networkStatusMessage(client);
  const networkUnavailable = isNetworkUnavailable(client);
  const ubuntuView = ubuntuInventoryView(client);
  const firmwareView = firmwareInventoryView(client);
  const ubuntuUpdateCount = ubuntuView.count;
  const hasUbuntuUpdates = Number.isFinite(ubuntuUpdateCount) && ubuntuUpdateCount > 0;
  const pendingChromeAction = normalizeText(client?.pending_chrome_action || "none");
  const hasPendingChromeAction = pendingChromeAction && pendingChromeAction !== "none";
  const livestreamStatus = normalizeText(client?.livestream_status || "idle");
  const livestreamExpectedRunning = ["running", "starting", "restarting"].includes(livestreamStatus);
  const timeSyncStatus = normalizeText(client?.time_sync_status || "unknown");
  const timeSyncLevel = timeSyncStatus === "ok" ? "ok" : timeSyncStatus === "warning" ? "warn" : timeSyncStatus === "critical" ? "error" : "neutral";
  const timeSyncMessage = statusText(client?.time_sync_message, "Tidsstatus er endnu ikke rapporteret");

  const getStatusLevel = (value) => {
    const s = normalizeText(value);
    if (!s) return "neutral";
    if (["kører", "aktiv", "klar", "running", "active", "success", "ready", "applied", "detected", "up_to_date", "normal", "approved", "ja", "ok"].includes(s)) return "ok";
    if (["warning", "advarsel"].includes(s)) return "warn";
    if (["critical", "kritisk"].includes(s)) return "error";
    if (["requested", "starting", "preparing", "fetching_manifest", "downloading", "verifying", "installing", "stopping_services", "pending", "applying", "opdaterer", "starter", "stopper", "rebooting", "shutdown", "shutting_down"].includes(s)) return "info";
    if (["none", "ingen", "nej", "false", "0", "idle", "inactive", "stoppet", "stop", "disabled"].includes(s)) return "neutral";
    if (["fejl", "failed", "error", "mangler", "not-found", "stale"].includes(s)) return "error";
    return "neutral";
  };

  const getBooleanLevel = (value, trueLevel = "warn", falseLevel = "ok") => (
    value === true ? trueLevel : value === false ? falseLevel : "neutral"
  );

  const getServiceLevel = (row) => diagnosticServiceLevel(row.value, {
    online: isOnline, expectedActive: row.unit !== "clientflow-remote-desktop-agent.service" && row.required !== false && !row.expectedStoppedOk,
  });

  const getLivestreamServiceLevel = (value) => diagnosticServiceLevel(value, {
    online: isOnline, expectedActive: livestreamExpectedRunning,
  });

  const getRowLevel = (row) => {
    if (row.level) return row.level;
    if (row.service) return getServiceLevel(row);
    if (row.livestreamService) return getLivestreamServiceLevel(row.value);
    if (row.error) return hasDiagnosticValue(row.rawValue ?? row.value) ? "error" : "ok";
    if (row.boolean !== undefined) return getBooleanLevel(row.boolean, row.trueLevel || "warn", row.falseLevel || "ok");
    if (row.status) return getStatusLevel(row.rawValue ?? row.value);
    return "neutral";
  };

  const criticalServiceRows = [
    { label: "Backend sync", value: client?.service_clientflow_status, service: true, unit: "clientflow-status-agent.service" },
    { label: "Kalender", value: client?.service_calendar_status, service: true, unit: "clientflow-calendar.service" },
    { label: "Browser Guard", value: client?.service_browser_guard_status, service: true, unit: "clientflow-browser-guard.service" },
    { label: "Terminal", value: client?.service_remote_terminal_status, service: true, unit: "clientflow-terminal-agent.service" },
    { label: "Administrator terminal", value: client?.service_admin_terminal_status, service: true, unit: "clientflow-root-terminal-broker.socket" },
    { label: "Fjernskrivebord", value: client?.service_remote_desktop_status, service: true, unit: "clientflow-remote-desktop-agent.service" },
  ];

  const supportServiceRows = [
    { label: "Livestream service", value: client?.service_livestream_status, livestreamService: true, unit: "clientflow-livestream-producer.service", helper: livestreamExpectedRunning ? "Skal køre når livestream er åbnet/ønsket" : "Må gerne være stoppet når livestream ikke bruges" },
    { label: "Livestream-proces", value: mediaView.process, level: mediaView.processLevel, helper: "Seneste generationsbundne producerstatus" },
    { label: "Ubuntu update broker", value: client?.service_ubuntu_update_status, service: true, unit: "clientflow-system-broker.socket", helper: "Canonical broker/socket for privilegerede Ubuntu update-kommandoer" },
  ];

  const serviceRows = [...criticalServiceRows, ...supportServiceRows];
  const serviceLevels = serviceRows.map(getRowLevel);
  const serviceSummary = summarizeServiceLevels(serviceLevels);
  const unverifiedServiceRows = serviceRows.filter((_, index) =>
    !["ok", "warn", "error"].includes(serviceLevels[index]),
  );
  const serviceIssues = serviceRows.filter((_, index) =>
    ["warn", "error"].includes(serviceLevels[index]),
  );
  const systemdIssues = serviceIssues.filter((row) => row.label !== "Livestream-proces");
  const hasServiceErrors = serviceLevels.includes("error");
  const livestreamProcessIssues = serviceIssues.filter((row) => row.label === "Livestream-proces");

  const lifecycleLabelMap = {
    reboot_started: "Genstart startet",
    reboot_completed: "Genstart fuldført",
    shutdown_started: "Nedlukning startet",
    boot_detected: "Boot registreret",
    boot_after_shutdown: "Boot efter nedlukning",
  };
  const lifecycleEventLabel = lifecycleLabelMap[normalizeText(client?.last_power_event)] || statusText(client?.last_power_event, "Ingen");
  const dailyReboot = calendarRebootView(client?.calendar_daily_reboot);

  const attentionItems = [
    onlineValue === false ? { label: "Klienten er offline", level: "error", value: "Seneste kontakt fremgår af tekniske detaljer" } : null,
    onlineValue !== true && onlineValue !== false ? { label: "Forbindelse ikke verificeret", level: "neutral", value: "Aktuel online-status mangler" } : null,
    networkUnavailable ? { label: "Netværk mangler", level: "error", value: networkMessage } : null,
    systemdIssues.length > 0 ? { label: `${systemdIssues.length} systemd-status kræver tjek`, level: systemdIssues.some((row) => getRowLevel(row) === "error") ? "error" : "warn", value: systemdIssues.map((row) => row.label).join(", ") } : null,
    livestreamProcessIssues.length > 0 ? { label: "Livestream-proces kræver tjek", level: livestreamProcessIssues.some((row) => getRowLevel(row) === "error") ? "error" : "warn", value: "Processtatus afviger fra ønsket livestream-tilstand" } : null,
    hasPendingChromeAction ? { label: "Pending browser-handling", level: "info", value: client?.pending_chrome_action } : null,
    client?.pending_reboot ? { label: "Pending reboot", level: "warn", value: "Ja" } : null,
    client?.pending_shutdown ? { label: "Pending shutdown", level: "warn", value: "Ja" } : null,
    client?.pending_os_update ? { label: "Ubuntu-opdatering venter", level: "info", value: "Ja" } : null,
    hasUbuntuUpdates ? { label: "Ubuntu-pakker klar", level: "warn", value: ubuntuView.label } : null,
    mediaError ? { label: "Livestream-diagnostik ikke verificeret", level: "neutral", value: "Kunne ikke hente generationen. Forsøger igen." } : null,
    mediaView.level === "error" || mediaView.level === "warn" ? { label: "Livestream kræver tjek", level: mediaView.level, value: media?.error_code || mediaView.state } : null,
    hasDiagnosticValue(client?.display_resolution_error) ? { label: "Display-fejl", level: "error", value: client?.display_resolution_error } : null,
    timeSyncLevel === "error" ? { label: "Systemtid er kritisk", level: "error", value: timeSyncMessage } : null,
    timeSyncLevel === "warn" ? { label: "Systemtid kræver tjek", level: "warn", value: timeSyncMessage } : null,
    serviceSummary.unverified > 0 ? { label: "Services ikke verificeret", level: "neutral", value: `${serviceSummary.unverified} mangler bekræftet OK-status: ${unverifiedServiceRows.map((row) => row.label).join(", ")}` } : null,
    !networkUnavailable && networkLevel === "neutral" ? { label: "Netværk ikke verificeret", level: "neutral", value: networkMessage } : null,
    timeSyncLevel === "neutral" ? { label: "Systemtid ikke verificeret", level: "neutral", value: timeSyncMessage } : null,
  ].filter(Boolean);

  const criticalIssues = criticalServiceRows.filter((row) => ["warn", "error"].includes(getRowLevel(row)));
  const supportIssues = supportServiceRows.filter((row) => ["warn", "error"].includes(getRowLevel(row)));

  const serviceIssueText = [
    ...(serviceIssues.length ? [`${serviceIssues.length} kræver tjek`] : []),
    ...(serviceSummary.unverified ? [`${serviceSummary.unverified} uden bekræftet OK-status`] : []),
  ].join(" · ") || "Alle overvågede services er bekræftet OK";
  const displaySummary = formatResolution(client?.display_resolution_current_width, client?.display_resolution_current_height);

  const summaryCards = [
    {
      label: "Klient",
      value: isOnline ? "Online" : onlineValue === false ? "Offline" : "Ukendt",
      helper: statusText(client?.client_version ? `v${String(client.client_version).replace(/^v/i, "")}` : ""),
      level: isOnline ? "ok" : onlineValue === false ? "error" : "neutral",
    },
    {
      label: "Netværk",
      value: networkUnavailable ? "Mangler" : networkLevel === "ok" ? "OK" : "Ukendt",
      helper: networkMessage,
      level: networkLevel,
    },
    {
      label: "Services",
      value: `${serviceSummary.ok}/${serviceSummary.total} OK`,
      helper: serviceIssueText,
      level: hasServiceErrors ? "error" : serviceSummary.issues ? "warn" : serviceSummary.unverified ? "neutral" : "ok",
    },
    {
      label: "Systemtid",
      value: timeSyncStatus === "ok" ? "Korrekt" : timeSyncStatus === "warning" ? "Advarsel" : timeSyncStatus === "critical" ? "Kritisk" : "Ukendt",
      helper: timeSyncMessage,
      level: timeSyncLevel,
    },
  ];

  const overviewSections = [
    {
      title: "Driftsoverblik",
      description: "De felter man normalt skal bruge først ved fejlsøgning.",
      columns: 2,
      rows: [
        { label: "Klientnavn", value: client?.name || client?.client_name },
        { label: "ClientFlow version", value: client?.client_version ? `v${String(client.client_version).replace(/^v/i, "")}` : "" },
        { label: "State", value: client?.state, status: true },
        { label: "Sidst set", value: formatDiagnosticDate(client?.presence?.status?.reported_at) },
        { label: "Chrome status", value: client?.chrome_status, status: true, wide: true },
        { label: "Fuldskærm", value: client?.browser_fullscreen === "fullscreen" ? "Ja" : client?.browser_fullscreen === "windowed" ? "Nej" : "Ukendt", level: client?.browser_fullscreen === "fullscreen" ? "ok" : client?.browser_fullscreen === "windowed" ? "warn" : "neutral" },
        { label: "Netværk", value: networkMessage, level: networkLevel, wide: true },
        { label: "Display", value: `${displaySummary} · ${statusText(client?.display_resolution_current_output)}`, level: getStatusLevel(client?.display_resolution_status) },
        { label: "Ubuntu updates", value: ubuntuView.label, level: ubuntuView.level },
      ],
    },
    {
      title: "Systemtid",
      description: "Backend-kontrolleret status for tidszone, NTP og afvigelse fra serverens UTC-tid.",
      columns: 2,
      rows: [
        { label: "Status", value: client?.time_sync_status, status: true, level: timeSyncLevel },
        { label: "Tidszone", value: client?.system_timezone, level: client?.system_timezone === "Europe/Copenhagen" ? "ok" : hasDiagnosticValue(client?.system_timezone) ? "error" : "neutral" },
        { label: "NTP aktiveret", value: formatDiagnosticBoolean(client?.ntp_enabled), boolean: client?.ntp_enabled, trueLevel: "ok", falseLevel: "error" },
        { label: "NTP synkroniseret", value: formatDiagnosticBoolean(client?.ntp_synchronized), boolean: client?.ntp_synchronized, trueLevel: "ok", falseLevel: "error" },
        { label: "Ur-afvigelse", value: formatClockDrift(client?.clock_drift_seconds), level: timeSyncLevel },
        { label: "Klientens UTC-tid", value: formatDiagnosticDate(client?.client_time_utc) },
        { label: "Vurdering", value: timeSyncMessage, level: timeSyncLevel, wide: true },
      ],
    },
    {
      title: "Vigtige services",
      description: "Kerneservices vises her. Den fulde systemd-liste ligger under tekniske detaljer.",
      columns: 2,
      rows: [
        { label: "Backend sync", value: client?.service_clientflow_status, service: true, unit: "clientflow-status-agent.service" },
        { label: "Kalender", value: client?.service_calendar_status, service: true, unit: "clientflow-calendar.service" },
        { label: "Browser Guard", value: client?.service_browser_guard_status, service: true, unit: "clientflow-browser-guard.service" },
        { label: "Fjernskrivebord", value: client?.service_remote_desktop_status, service: true, unit: "clientflow-remote-desktop-agent.service" },
        { label: "Livestream", value: mediaView.state, level: mediaView.level, helper: `Service: ${statusText(client?.service_livestream_status, "ukendt")}` },
      ],
    },
  ];

  const technicalSections = [
    {
      title: "Kritiske systemd services",
      description: "Services der normalt skal køre hele tiden på en godkendt klient.",
      columns: 2,
      rows: criticalServiceRows,
    },
    {
      title: "Support og oneshot systemd services",
      description: "Livestream, opdatering og lifecycle. Klar/Stop kan være normal status afhængigt af service-type.",
      columns: 2,
      rows: supportServiceRows,
    },
    {
      title: "Lifecycle / strøm",
      description: "Seneste boot/reboot/shutdown-hændelse. State viser aktuel tilstand; lifecycle viser historik.",
      columns: 2,
      rows: [
        { label: "Seneste hændelse", value: lifecycleEventLabel, status: true },
        { label: "Kalendergenstart", value: dailyReboot.label, helper: dailyReboot.title, level: dailyReboot.color === "error" ? "error" : dailyReboot.color === "warning" ? "warn" : dailyReboot.color === "success" ? "ok" : "neutral", wide: true },
        { label: "Kilde", value: client?.last_power_event_source, fallback: "ukendt", status: true },
        { label: "Event-tid", value: formatDiagnosticDate(client?.last_power_event_at) },
        { label: "Seneste boot", value: formatDiagnosticDate(client?.last_boot_at) },
        { label: "Boot ID", value: client?.last_boot_id, copy: true, wide: true },
        { label: "Reboot startet", value: formatDiagnosticDate(client?.last_reboot_started_at) },
        { label: "Shutdown startet", value: formatDiagnosticDate(client?.last_shutdown_started_at) },
      ],
    },
    {
      title: "Klient / OS",
      description: "Identitet, versioner og seneste kontakt.",
      columns: 2,
      rows: [
        { label: "Klient ID", value: client?.id, copy: true },
        { label: "Navn", value: client?.name || client?.client_name },
        { label: "Machine ID", value: client?.machine_id, copy: true, wide: true },
        { label: "Online", value: formatDiagnosticBoolean(onlineValue), boolean: !isOnline, trueLevel: "error", falseLevel: "ok" },
        { label: "Status", value: client?.status, status: true },
        { label: "State", value: client?.state, status: true },
        { label: "ClientFlow version", value: client?.client_version ? `v${String(client.client_version).replace(/^v/i, "")}` : "" },
        { label: "Ubuntu version", value: client?.ubuntu_version },
        { label: "Oppetid", value: formatUptime(client?.uptime) },
        { label: "Sidst set", value: formatDiagnosticDate(client?.presence?.status?.reported_at) },
      ],
    },
    {
      title: "Systemtid / NTP",
      description: "ClientFlow status-domain rapporterer tidszone/NTP. Backend beregner ur-afvigelsen ved modtagelse.",
      columns: 2,
      rows: [
        { label: "Tidsstatus", value: client?.time_sync_status, status: true, level: timeSyncLevel },
        { label: "Tidszone", value: client?.system_timezone, copy: true },
        { label: "NTP aktiveret", value: formatDiagnosticBoolean(client?.ntp_enabled), boolean: client?.ntp_enabled, trueLevel: "ok", falseLevel: "error" },
        { label: "NTP synkroniseret", value: formatDiagnosticBoolean(client?.ntp_synchronized), boolean: client?.ntp_synchronized, trueLevel: "ok", falseLevel: "error" },
        { label: "Klientens UTC-tid", value: formatDiagnosticDate(client?.client_time_utc) },
        { label: "Ur-afvigelse", value: formatClockDrift(client?.clock_drift_seconds), level: timeSyncLevel },
        { label: "Backend-vurdering", value: timeSyncMessage, level: timeSyncLevel, wide: true },
      ],
    },
    {
      title: "Netværk",
      description: "Aktiv forbindelse først, derefter adaptere.",
      columns: 2,
      rows: [
        { label: "Netværksstatus", value: networkMessage, level: networkLevel, wide: true },
        { label: "Statuskode", value: client?.network_status || "unknown", status: true },
        { label: "Aktiv type", value: client?.active_network_type, status: true },
        { label: "Aktivt interface", value: client?.active_network_interface, copy: true },
        { label: "Aktiv IP", value: client?.active_network_ip, copy: true },
        { label: "Aktiv MAC", value: client?.active_network_mac, copy: true },
        { label: "WLAN IP", value: client?.wifi_ip_address, copy: true },
        { label: "WLAN MAC", value: client?.wifi_mac_address, copy: true },
        { label: "LAN IP", value: client?.lan_ip_address, copy: true, fallback: "Ingen" },
        { label: "LAN MAC", value: client?.lan_mac_address, copy: true, fallback: "Ingen" },
      ],
    },
    {
      title: "Browser / kiosk",
      description: "Seneste kiosk-step og backend-pending handlinger.",
      columns: 2,
      rows: [
        { label: "Chrome status", value: client?.chrome_status, status: true, wide: true },
        { label: "Fuldskærm", value: client?.browser_fullscreen === "fullscreen" ? "Ja" : client?.browser_fullscreen === "windowed" ? "Nej" : "Ukendt", level: client?.browser_fullscreen === "fullscreen" ? "ok" : client?.browser_fullscreen === "windowed" ? "warn" : "neutral" },
        { label: "Chrome step", value: client?.chrome_step, copy: true },
        { label: "Chrome farve", value: client?.chrome_color, status: true },
        { label: "Chrome opdateret", value: formatDiagnosticDate(client?.chrome_last_updated) },
        { label: "Pending action", value: hasPendingChromeAction ? client?.pending_chrome_action : "Ingen", level: hasPendingChromeAction ? "info" : "ok" },
        { label: "Pending source", value: client?.pending_chrome_action_source, fallback: "Ingen" },
        { label: "Pending reboot", value: formatDiagnosticBoolean(client?.pending_reboot), boolean: client?.pending_reboot },
        { label: "Pending shutdown", value: formatDiagnosticBoolean(client?.pending_shutdown), boolean: client?.pending_shutdown },
      ],
    },
    {
      title: "Livestream",
      description: "Ønsket tilstand, faktisk rapporteret proces og medieaktivitet fra Livestream v2.",
      columns: 2,
      rows: [
        { label: "Ønsket Livestream", value: media?.desired_state },
        { label: "Generation", value: mediaView.state, level: mediaView.level },
        { label: "Livestream service", value: client?.service_livestream_status, livestreamService: true, unit: "clientflow-livestream-producer.service" },
        { label: "Livestream-proces", value: mediaView.process, level: mediaView.processLevel },
        { label: "Seneste medieupload", value: formatDiagnosticDate(media?.last_upload_at), helper: "Seneste generation; ikke nødvendigvis et videosegment" },
        { label: "Seneste manifest", value: formatDiagnosticDate(media?.last_manifest_at) },
        { label: "Seneste agentrapport", value: formatDiagnosticDate(media?.agent_reported_at) },
        { label: "Generationsfejl", value: media ? (media.error_code || "Ingen registreret") : "Ikke verificeret", level: mediaView.level === "error" ? "error" : "neutral", wide: true },
      ],
    },
    {
      title: "Display",
      description: "Faktisk output øverst; ønsket config nedenunder.",
      columns: 2,
      rows: [
        { label: "Display status", value: client?.display_resolution_status, status: true },
        { label: "Output", value: client?.display_resolution_current_output, copy: true },
        { label: "Aktuel opløsning", value: formatResolution(client?.display_resolution_current_width, client?.display_resolution_current_height) },
        { label: "Aktuel refresh", value: formatRefreshRate(client?.display_resolution_current_refresh_rate) },
        { label: "Fundne outputs", value: summarizeDetectedDisplays(client?.display_detected_outputs), wide: true },
        { label: "Sidst detekteret", value: formatDiagnosticDate(client?.display_detected_updated_at), wide: true },
        { label: "Sidst anvendt", value: formatDiagnosticDate(client?.display_resolution_last_applied_at), wide: true },
        { label: "Ønsket preset", value: client?.display_resolution_preset },
        { label: "Ønsket mode", value: client?.display_resolution_mode },
        { label: "Ønsket opløsning", value: formatResolution(client?.display_resolution_width, client?.display_resolution_height) },
        { label: "Ønsket refresh", value: formatRefreshRate(client?.display_resolution_refresh_rate) },
        { label: "Rotation", value: client?.display_resolution_rotation },
        { label: "Display action", value: client?.display_resolution_action, fallback: "Ingen" },
        { label: "Config opdateret", value: formatDiagnosticDate(client?.display_resolution_updated_at) },
        { label: "Display fejl", value: client?.display_resolution_error, fallback: "Ingen", error: true, wide: true },
      ],
    },
    {
      title: "Opdateringer",
      description: "Verificerede Ubuntu- og firmwaremålinger fra System-agenten. ClientFlow-deployments vises i Software-panelet.",
      columns: 2,
      rows: [
        { label: "Ubuntu-pakker", value: ubuntuView.label, level: ubuntuView.level },
        { label: "Firmware", value: firmwareView.label, level: firmwareView.level },
        { label: "Ubuntu update broker", value: client?.service_ubuntu_update_status, service: true, unit: "clientflow-system-broker.socket" },
        { label: "Pending OS update", value: formatDiagnosticBoolean(client?.pending_os_update), boolean: client?.pending_os_update, trueLevel: "info" },
      ],
    },
  ];

  const [showOverviewDetails, setShowOverviewDetails] = React.useState(false);
  const [showTechnicalDetails, setShowTechnicalDetails] = React.useState(false);

  const renderStatusDot = (level) => {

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
  };

  const renderSummaryCard = (card) => {
    const color = levelColors[card.level] || levelColors.neutral;
    return (
      <Grid
        key={card.label}
        size={{
          xs: 12,
          sm: 6,
          md: 3
        }}>
        <Box
          sx={{
            p: 1.15,
            height: "100%",
            borderRadius: 2,
            background: levelBackgrounds[card.level] || FIELD_BG,
            border: `1px solid ${color}55`,
            boxShadow: "inset 0 1px 0 rgba(255,255,255,0.04)",
          }}
        >
          <Stack direction="row" spacing={0.75} sx={{
            alignItems: "center"
          }}>
            {renderStatusDot(card.level)}
            <Typography variant="caption" sx={{ color: MUTED, fontWeight: 900, textTransform: "uppercase", letterSpacing: 0.55 }}>
              {card.label}
            </Typography>
          </Stack>
          <Typography sx={{ mt: 0.5, color: TEXT, fontWeight: 950, lineHeight: 1.16, overflowWrap: "anywhere" }}>
            {card.value}
          </Typography>
          <Typography variant="caption" sx={{ display: "block", mt: 0.35, color: MUTED, overflowWrap: "anywhere" }}>
            {card.helper}
          </Typography>
        </Box>
      </Grid>
    );
  };

  const renderDiagnosticRow = (row) => {
    const level = getRowLevel(row);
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
              {renderStatusDot(level)}
              <Typography variant="caption" sx={{ color: MUTED, fontWeight: 850, lineHeight: 1.2 }}>
                {row.label}
              </Typography>
            </Stack>
            {row.copy ? <CopyButton value={value} /> : null}
          </Stack>
          <Typography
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
  };

  const renderSection = (section) => (
    <Grid
      key={section.title}
      size={{
        xs: 12,
        md: section.columns === 1 ? 12 : 6
      }}>
      <Box
        sx={{
          height: "100%",
          p: 1.25,
          borderRadius: 2,
          background: "rgba(15,23,42,0.72)",
          border: `1px solid ${BORDER}`,
        }}
      >
        <Stack spacing={0.35} sx={{ mb: 1.15 }}>
          <Typography sx={{ color: TEXT, fontWeight: 950, lineHeight: 1.15 }}>{section.title}</Typography>
          {section.description && (
            <Typography variant="body2" sx={{ color: MUTED, lineHeight: 1.35 }}>
              {section.description}
            </Typography>
          )}
        </Stack>
        <Grid container spacing={0.85}>
          {section.rows.map(renderDiagnosticRow)}
        </Grid>
      </Box>
    </Grid>
  );

  return (
    <DataPanel
      title="Diagnostik"
      description="Aktuelle fejl og status. Synlig for superadministratorer og brugere med Se-adgang."
      action={
        <Stack direction={{ xs: "column", sm: "row" }} spacing={1} sx={{
          alignItems: { xs: "flex-start", sm: "center" }
        }}>
          <Typography variant="caption" sx={{ color: MUTED, fontWeight: 800 }}>
            Seneste rapport: {formatDiagnosticDate(client?.diagnostics_updated_at)}
          </Typography>
          {onRefresh ? (
            <Button size="small" variant="outlined" startIcon={<RefreshIcon />} onClick={refreshDiagnostics} sx={{ borderRadius: 999, color: TEXT, borderColor: BORDER }}>
              Opdater
            </Button>
          ) : null}
        </Stack>
      }
    >
      <Stack spacing={1.5}>
        <Box
          sx={{
            p: 1.15,
            borderRadius: 2,
            background: attentionItems.length ? "rgba(251,191,36,0.09)" : "rgba(34,197,94,0.08)",
            border: attentionItems.length ? "1px solid rgba(251,191,36,0.28)" : "1px solid rgba(34,197,94,0.22)",
          }}
        >
          <Stack spacing={0.75}>
            <Typography sx={{ color: TEXT, fontWeight: 950 }}>
              {attentionItems.length ? "Kræver opmærksomhed" : "Ingen registrerede diagnostikproblemer"}
            </Typography>
            {attentionItems.length ? attentionItems.map((item) => (
              <Stack key={item.label} direction={{ xs: "column", sm: "row" }} spacing={0.75} sx={{
                alignItems: { xs: "flex-start", sm: "center" }
              }}>
                {renderStatusDot(item.level)}
                <Typography variant="body2" sx={{ color: TEXT, fontWeight: 850 }}>{item.label}</Typography>
                <Typography variant="body2" sx={{ color: MUTED, overflowWrap: "anywhere" }}>{item.value}</Typography>
              </Stack>
            )) : (
              <Typography variant="body2" sx={{ color: MUTED }}>
                Ingen problemer i den senest rapporterede diagnostik.
              </Typography>
            )}
          </Stack>
        </Box>

        <Grid container spacing={1} sx={{
          alignItems: "stretch"
        }}>
          {summaryCards.map(renderSummaryCard)}
        </Grid>

        <Box
          sx={{ p: 1.15, borderRadius: 2, background: "rgba(15,23,42,0.24)", border: `1px solid ${BORDER}` }}
        >
          <Stack direction={{ xs: "column", sm: "row" }} spacing={1} sx={{ alignItems: { xs: "stretch", sm: "center" }, justifyContent: "space-between" }}>
            <Box>
              <Typography sx={{ color: TEXT, fontWeight: 950 }}>Supplerende driftsoplysninger</Typography>
 
            </Box>
            <Button
              size="small"
              variant="outlined"
              aria-expanded={showOverviewDetails}
              onClick={() => setShowOverviewDetails((value) => !value)}
              sx={{ borderRadius: 999, color: TEXT, borderColor: BORDER, flex: "0 0 auto" }}
            >
              {showOverviewDetails ? "Skjul driftsoplysninger" : "Vis driftsoplysninger"}
            </Button>
          </Stack>
          {showOverviewDetails && (
            <Grid container spacing={1.25} sx={{ mt: 1.15 }}>
              {overviewSections.map(renderSection)}
            </Grid>
          )}
        </Box>

        <Box
          sx={{
            p: 1.15,
            borderRadius: 2,
            background: "rgba(15,23,42,0.24)",
            border: `1px solid ${BORDER}`,
          }}
        >
          <Stack
            direction={{ xs: "column", sm: "row" }}
            spacing={1}
            sx={{
              alignItems: { xs: "flex-start", sm: "center" },
              justifyContent: "space-between"
            }}>
            <Box>
              <Typography sx={{ color: TEXT, fontWeight: 950 }}>Tekniske detaljer</Typography>
 
            </Box>
            <Button
              size="small"
              variant="outlined"
              aria-expanded={showTechnicalDetails}
              onClick={() => setShowTechnicalDetails((value) => !value)}
              sx={{ borderRadius: 999, color: TEXT, borderColor: BORDER, flex: "0 0 auto" }}
            >
              {showTechnicalDetails ? "Skjul tekniske detaljer" : "Vis tekniske detaljer"}
            </Button>
          </Stack>

          {showTechnicalDetails ? (
            <Grid container spacing={1.25} sx={{ mt: 1.15 }}>
              {technicalSections.map(renderSection)}
            </Grid>
          ) : null}
        </Box>
      </Stack>
    </DataPanel>
  );
}

export default function ClientDetailsInfoSection({
  client,
  markedDays,
  uptime,
  lastSeen,
  setCalendarDialogOpen,
  clientOnline,
  calendarLoading = false,
  showSnackbar,
  onUbuntuUpdateStarted,
  onDiagnosticsRefresh,
  onConfigSaved,
  handleClientAction,
  clientflowDeployment,
  onClientflowDeploymentChange,
}) {
  const theme = useTheme();
  const isMobile = useMediaQuery(theme.breakpoints.down("sm"));
  const { user } = useAuth();
  const isSuperadmin = user?.role === "superadmin";
  const isViewer = user?.role === "viewer";
  const canViewDiagnostics = isSuperadmin || isViewer;
  const [activeTab, setActiveTab] = React.useState("calendar");

  const tabs = React.useMemo(() => {
    const base = [
      { value: "calendar", label: "Kalender" },
      { value: "system", label: "System" },
      { value: "network", label: "Netværk" },
      { value: "config", label: "Konfiguration" },
    ];
    if (canViewDiagnostics) base.push({ value: "diagnostics", label: "Diagnostik" });
    return base;
  }, [canViewDiagnostics]);

  React.useEffect(() => {
    if (!tabs.some((tab) => tab.value === activeTab)) {
      setActiveTab("calendar");
    }
  }, [activeTab, tabs]);

  const currentTab = tabs.some((tab) => tab.value === activeTab) ? activeTab : "calendar";

  // Configuration and Diagnostics no longer start parallel full-client polling.
  // Their live values arrive on the parent /chrome-status poll, which is 1s
  // during active transitions and 5s while stable. Manual refresh remains
  // available for an explicit full re-read.

  return (
    <Box sx={{ color: TEXT }}>
      <Box
        sx={{
          mb: 2,
          borderRadius: 2,
          background: "rgba(15,23,42,0.48)",
          border: "1px solid rgba(148,163,184,0.30)",
          overflow: "hidden",
        }}
      >
        <Tabs
          value={currentTab}
          onChange={(_event, value) => setActiveTab(value)}
          variant={isMobile ? "scrollable" : "standard"}
          scrollButtons={isMobile ? "auto" : false}
          allowScrollButtonsMobile
          sx={{
            minHeight: 46,
            px: 0.5,
            "& .MuiTabs-indicator": { height: 3, borderRadius: 999, backgroundColor: "#38bdf8" },
            "& .MuiTab-root": {
              minHeight: 46,
              textTransform: "none",
              fontWeight: 900,
              color: MUTED,
            },
            "& .Mui-selected": { color: `${TEXT} !important` },
          }}
        >
          {tabs.map((tab) => <Tab key={tab.value} value={tab.value} label={tab.label} />)}
        </Tabs>
      </Box>

      {currentTab === "calendar" && (
        <ScheduleStrip
          markedDays={markedDays || {}}
          calendarLoading={calendarLoading}
          clientId={client?.id}
          onOpenCalendar={() => setCalendarDialogOpen?.(true)}
          onCalendarDaySaved={onConfigSaved || onDiagnosticsRefresh}
          organizationTimes={client?.organization_times || client?.organizationTimes || null}
        />
      )}

      {currentTab === "system" && (
        <SystemPanel
          client={client}
          uptime={uptime}
          lastSeen={lastSeen}
          clientOnline={clientOnline}
          showSnackbar={showSnackbar}
          onUbuntuUpdateStarted={onUbuntuUpdateStarted}
          onDiagnosticsRefresh={onDiagnosticsRefresh}
          clientflowDeployment={clientflowDeployment}
          onClientflowDeploymentChange={onClientflowDeploymentChange}
        />
      )}

      {currentTab === "network" && <NetworkPanel client={client} clientOnline={clientOnline} />}

      {currentTab === "config" && (
        <ConfigurationPanel
          key={client?.id}
          client={client}
          showSnackbar={showSnackbar}
          onSaved={onConfigSaved || onDiagnosticsRefresh}
          onRefresh={onDiagnosticsRefresh}
          handleClientAction={handleClientAction}
          clientOnline={clientOnline}
        />
      )}

      {currentTab === "diagnostics" && canViewDiagnostics && (
        <DiagnosticsPanel client={client} onRefresh={onDiagnosticsRefresh} />
      )}
    </Box>
  );
}
