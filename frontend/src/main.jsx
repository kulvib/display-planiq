import React from "react";
import { createRoot } from "react-dom/client";
import { ThemeProvider, CssBaseline, Box } from "@mui/material";
import App from "./App";
import PlanIQFooter from "./components/PlanIQFooter";
import { AuthProvider } from "./auth/AuthProvider";
import MaintenanceGate from "./auth/MaintenanceGate";
import { BrowserRouter } from "react-router-dom";
import theme from "./theme";
import { AppSnackbarProvider } from "./components/AppSnackbar";
import { MACHINE_BROWSER_PATH } from "./qualification/machineBrowserReadContract.mjs";

const MachineBrowserReadOnly = React.lazy(() => import("./qualification/MachineBrowserReadOnly.jsx"));

const container = document.getElementById("root");
const root = createRoot(container);
const machineSurface = window.location.pathname === MACHINE_BROWSER_PATH && !window.location.search && !window.location.hash;
root.render(machineSurface ? (
  <React.StrictMode>
    <ThemeProvider theme={theme}>
      <CssBaseline />
      <React.Suspense fallback={<div role="status">Indlæser kvalifikation</div>}>
        <MachineBrowserReadOnly />
      </React.Suspense>
    </ThemeProvider>
  </React.StrictMode>
) : (
  <React.StrictMode>
    <BrowserRouter>
      <ThemeProvider theme={theme}>
        <CssBaseline />
        <AppSnackbarProvider>
          <AuthProvider>
            <Box sx={{ minHeight: "100dvh", display: "flex", flexDirection: "column", minWidth: 0 }}>
              <Box sx={{ flex: "1 0 auto", minWidth: 0, display: "flex", flexDirection: "column" }}>
                <MaintenanceGate>
                  <App />
                </MaintenanceGate>
              </Box>
              <PlanIQFooter />
            </Box>
          </AuthProvider>
        </AppSnackbarProvider>
      </ThemeProvider>
    </BrowserRouter>
  </React.StrictMode>
));
