import React, { useCallback, useEffect, useMemo } from "react";
import { useSearchParams } from "react-router-dom";
import {
  Alert,
  Box,
  Button,
  Chip,
  Divider,
  Paper,
  Stack,
  Typography,
} from "@mui/material";
import AccountTreeIcon from "@mui/icons-material/AccountTree";
import SecurityIcon from "@mui/icons-material/Security";
import RocketLaunchIcon from "@mui/icons-material/RocketLaunch";
import HistoryIcon from "@mui/icons-material/History";
import TroubleshootIcon from "@mui/icons-material/Troubleshoot";
import AdminPanelSettingsIcon from "@mui/icons-material/AdminPanelSettings";
import ConstructionIcon from "@mui/icons-material/Construction";
import GridViewIcon from "@mui/icons-material/GridView";
import BackupIcon from "@mui/icons-material/Backup";

import OrganizationAdministration from "./OrganizationAdministration";
import UserAdministration from "./UserAdministration";
import AccessErrorBoundary from "./AccessErrorBoundary";
import EnrollmentTokensPage from "./EnrollmentTokensPage";
import AuditLog from "./AuditLog";
import MaintenanceAdministration from "./MaintenanceAdministration";
import ClientFlowReleaseAdministration from "./ClientFlowReleaseAdministration";
import { useAuth } from "../../auth/AuthProvider";
import { groupAdminSections, sectionForGroup } from "./adminNavigation.mjs";
import { compactDarkChipSx } from "../../utils/chipStyles";
import {
  pageHeaderIconSx,
  pageHeaderPaperSx,
  pageShellSx,
} from "../../utils/layoutStyles";

const LivestreamOverview = React.lazy(() => import("./LivestreamOverview"));
const OperationalIncidents = React.lazy(() => import("./OperationalIncidents"));
const BackupAdministration = React.lazy(() => import("./BackupAdministration"));

const DEFAULT_SECTION = "organisation";

const SECTIONS = [
  {
    key: "organisation",
    label: "Organisation",
    icon: <AccountTreeIcon fontSize="small" />,
  },
  {
    key: "access",
    label: "Brugeradministration",
    icon: <SecurityIcon fontSize="small" />,
  },
  {
    key: "audit",
    label: "Audit-log",
    icon: <HistoryIcon fontSize="small" />,
    superadminOnly: true,
  },
  {
    key: "incidents",
    label: "Driftsfejl",
    icon: <TroubleshootIcon fontSize="small" />,
    superadminOnly: true,
    viewerAllowed: false,
  },
  {
    key: "installation",
    label: "Installation",
    icon: <RocketLaunchIcon fontSize="small" />,
    superadminOnly: true,
  },
  {
    key: "clientflow-releases",
    label: "ClientFlow Releases",
    icon: <RocketLaunchIcon fontSize="small" />,
    superadminOnly: true,
    viewerAllowed: false,
  },
  {
    key: "livestream",
    label: "Livestreams",
    icon: <GridViewIcon fontSize="small" />,
    superadminOnly: true,
    viewerAllowed: false,
  },
  {
    key: "maintenance",
    label: "Vedligeholdelse",
    icon: <ConstructionIcon fontSize="small" />,
    superadminOnly: true,
    viewerAllowed: false,
  },
  {
    key: "backup",
    label: "Backup og gendannelse",
    icon: <BackupIcon fontSize="small" />,
    superadminOnly: true,
    viewerAllowed: false,
  },
];

const panelSx = {
  borderRadius: 2,
  background: "rgba(15,23,42,0.74)",
  border: "1px solid rgba(148,163,184,0.16)",
  boxShadow: "0 24px 80px rgba(0,0,0,0.22)",
};

const GROUP_ICONS = {
  organization: <AccountTreeIcon fontSize="small" />,
  clients: <RocketLaunchIcon fontSize="small" />,
  operations: <TroubleshootIcon fontSize="small" />,
  system: <SecurityIcon fontSize="small" />,
};

function SectionButton({ section, active, onClick, group = false }) {
  return (
    <Button
      onClick={onClick}
      startIcon={section.icon}
      aria-current={active ? (group ? "true" : "page") : undefined}
      sx={{
        minHeight: 44,
        justifyContent: "flex-start",
        borderRadius: 2,
        px: 1.25,
        textTransform: "none",
        minWidth: 0,
        overflowWrap: "anywhere",
        lineHeight: 1.25,
        textAlign: "left",
        color: active ? "#f8fafc" : "rgba(203,213,225,0.74)",
        fontWeight: active ? 950 : 800,
        border: active
          ? "1px solid rgba(56,189,248,0.32)"
          : "1px solid rgba(148,163,184,0.24)",
        background: active
          ? "linear-gradient(90deg, rgba(56,189,248,0.20), rgba(20,184,166,0.10))"
          : "rgba(15,23,42,0.42)",
        "&:hover": {
          background: active
            ? "linear-gradient(90deg, rgba(56,189,248,0.26), rgba(20,184,166,0.14))"
            : "rgba(30,41,59,0.62)",
          borderColor: "rgba(148,163,184,0.24)",
        },
      }}
    >
      {section.label}
    </Button>
  );
}

export default function AdminPage() {
  const { user, isAdmin, isSuperadmin, isViewer } = useAuth();
  const [searchParams, setSearchParams] = useSearchParams();
  const requestedSection = searchParams.get("section") || DEFAULT_SECTION;

  const visibleSections = useMemo(
    () =>
      SECTIONS.filter(
        (section) => (section.key !== "access" || isAdmin || isSuperadmin) &&
          (!section.superadminOnly || isSuperadmin || (isViewer && section.viewerAllowed !== false)),
      ),
    [isAdmin, isSuperadmin, isViewer],
  );

  const fallbackSection = visibleSections[0]?.key || DEFAULT_SECTION;
  const activeSection = visibleSections.some(
    (section) => section.key === requestedSection,
  )
    ? requestedSection
    : fallbackSection;

  const setSection = useCallback(
    (key) => {
      const next = new URLSearchParams(searchParams);
      next.set("section", key);
      setSearchParams(next, { replace: false });
    },
    [searchParams, setSearchParams],
  );

  useEffect(() => {
    if (activeSection !== requestedSection) {
      const next = new URLSearchParams(searchParams);
      next.set("section", activeSection);
      setSearchParams(next, { replace: true });
    }
  }, [activeSection, requestedSection, searchParams, setSearchParams]);

  const groups = useMemo(() => groupAdminSections(visibleSections), [visibleSections]);
  const activeGroup = groups.find((group) => group.sections.some((section) => section.key === activeSection));

  return (
    <Box sx={{ ...pageShellSx, color: "#f8fafc" }}>
      <Stack spacing={2}>
        <Paper
          elevation={0}
          sx={{
            ...pageHeaderPaperSx,
            background:
              "linear-gradient(135deg, rgba(15,23,42,0.92), rgba(30,41,59,0.62))",
          }}
        >
          <Stack spacing={1.5}>
            <Stack
              direction={{ xs: "column", md: "row" }}
              spacing={1.4}
              sx={{
                alignItems: { xs: "stretch", md: "center" },
                justifyContent: "space-between"
              }}>
              <Stack
                direction="row"
                spacing={1.35}
                sx={{
                  alignItems: "center",
                  minWidth: 0
                }}>
                <Box sx={pageHeaderIconSx}>
                  <AdminPanelSettingsIcon />
                </Box>
                <Box sx={{
                  minWidth: 0
                }}>
                  <Typography
                    variant="h4"
                    sx={{
                      fontWeight: 950,
                      letterSpacing: -0.7,
                      fontSize: { xs: "1.55rem", sm: "2rem", md: "2.35rem" },
                    }}
                  >
                    Administration
                  </Typography>
                </Box>
              </Stack>

              <Stack
                direction="row"
                spacing={1}
                sx={{
                  alignItems: "center",
                  flexWrap: "wrap"
                }}>
                <Chip
                  label={
                    user?.role === "superadmin"
                      ? "Superadministrator"
                      : user?.role === "viewer"
                        ? "Se adgang"
                        : "Administrator"
                  }
                  sx={compactDarkChipSx(
                    user?.role === "superadmin"
                      ? "primary"
                      : user?.role === "viewer"
                        ? "info"
                        : "neutral",
                  )}
                />
              </Stack>
            </Stack>

            <Divider sx={{ borderColor: "rgba(148,163,184,0.12)" }} />

            <Box
              component="nav"
              aria-label="Administrationsområder"
              sx={{
                display: "grid",
                gridTemplateColumns: {
                  xs: "1fr",
                  sm: "repeat(2, minmax(0, 1fr))",
                  lg: "repeat(4, minmax(0, 1fr))",
                  xl: "repeat(4, minmax(0, 1fr))",
                },
                gap: 1,
              }}
            >
              {groups.map((group) => (
                <SectionButton
                  key={group.key}
                  section={{ ...group, icon: GROUP_ICONS[group.key] }}
                  group
                  active={group.key === activeGroup?.key}
                  onClick={() => {
                    const next = sectionForGroup(group, activeSection);
                    if (next && next !== activeSection) setSection(next);
                  }}
                />
              ))}
            </Box>

            {activeGroup?.sections.length > 1 && (
              <Box
                component="nav"
                aria-label={activeGroup.label}
                sx={{
                  display: "flex",
                  flexWrap: "wrap",
                  gap: 1,
                  pt: 1,
                  borderTop: "1px solid rgba(148,163,184,0.12)",
                  "& > button": { flex: { xs: "1 1 100%", sm: "0 1 auto" } },
                }}
              >
                {activeGroup.sections.map((section) => (
                  <SectionButton
                    key={section.key}
                    section={section}
                    active={section.key === activeSection}
                    onClick={() => {
                      if (section.key !== activeSection) setSection(section.key);
                    }}
                  />
                ))}
              </Box>
            )}
          </Stack>
        </Paper>

        {activeSection === "organisation" && (
          <Box>
            <OrganizationAdministration />
          </Box>
        )}

        {activeSection === "access" && (
          <Box>
            <AccessErrorBoundary>
              <UserAdministration />
            </AccessErrorBoundary>
          </Box>
        )}

        {activeSection === "audit" &&
          (isSuperadmin || isViewer ? (
            <Box>
              <AuditLog />
            </Box>
          ) : (
            <Alert severity="error">
              Kun superadministratorer og Se adgang kan se audit-log.
            </Alert>
          ))}

        {activeSection === "incidents" &&
          (isSuperadmin ? (
            <React.Suspense fallback={<Typography>Indlæser fejlhistorik …</Typography>}>
              <OperationalIncidents />
            </React.Suspense>
          ) : (
            <Alert severity="error">Kun superadministratorer kan se driftsfejl.</Alert>
          ))}

        {activeSection === "installation" &&
          (isSuperadmin || isViewer ? (
            <Box>
              <EnrollmentTokensPage />
            </Box>
          ) : (
            <Alert severity="error">
              Kun superadministratorer og Se adgang kan se installationskoder.
            </Alert>
          ))}

        {activeSection === "clientflow-releases" &&
          (isSuperadmin ? <ClientFlowReleaseAdministration /> : <Alert severity="error">Kun superadministratorer kan se releaseadministration.</Alert>)}

        {activeSection === "livestream" &&
          (isSuperadmin ? (
            <Box>
              <React.Suspense fallback={<Typography color="text.secondary">Indlæser livestreams …</Typography>}>
                <LivestreamOverview />
              </React.Suspense>
            </Box>
          ) : (
            <Alert severity="error">
              Kun superadministratorer kan se alle klienters livestream.
            </Alert>
          ))}

        {activeSection === "backup" && isSuperadmin && (
          <React.Suspense fallback={<Typography>Indlæser backup …</Typography>}>
            <BackupAdministration />
          </React.Suspense>
        )}

        {activeSection === "maintenance" &&
          (isSuperadmin ? (
            <Box>
              <MaintenanceAdministration />
            </Box>
          ) : (
            <Alert severity="error">
              Kun superadministratorer kan styre vedligeholdelsestilstand.
            </Alert>
          ))}
      </Stack>
    </Box>
  );
}
