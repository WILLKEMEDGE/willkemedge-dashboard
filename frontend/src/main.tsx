import { MutationCache, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React from "react";
import ReactDOM from "react-dom/client";
import { Toaster } from "react-hot-toast";
import { BrowserRouter } from "react-router-dom";

import App from "./App";
import ErrorBoundary from "./components/ErrorBoundary";
import { AuthProvider } from "./hooks/useAuth";
import { reloadOnMissingChunk } from "./lib/chunkReload";
import { listenForInstallPrompt } from "./lib/install";
import { initSentry } from "./lib/sentry";
import { initTheme } from "./lib/theme";
import "@fontsource-variable/inter";
import "./index.css";

// Initialise error monitoring before anything renders (no-op without DSN).
initSentry();

// Both events can fire before React mounts, so listen from the start.
listenForInstallPrompt();
reloadOnMissingChunk();

// Before first paint, to avoid a flash of the wrong theme.
initTheme();

// Any change that succeeds — a payment, credit, water reading, move-out,
// manual income, deposit edit — can move the books. Rather than every mutation
// remembering to say so, all of them refresh the money screens: the reports
// and accounting figures and the dashboard. Only screens on display refetch.
const mutationCache = new MutationCache({
  onSuccess: () => {
    void queryClient.invalidateQueries({ queryKey: ["reports"] });
    void queryClient.invalidateQueries({ queryKey: ["dashboard"] });
  },
});

const queryClient: QueryClient = new QueryClient({
  mutationCache,
  defaultOptions: {
    queries: {
      refetchOnWindowFocus: false,
      retry: 1,
    },
    // By default a change made offline is held and sent on reconnect. That must
    // never happen to a payment or refund: fail now, while the person can see it.
    mutations: { networkMode: "always" },
  },
});

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <ErrorBoundary>
      <QueryClientProvider client={queryClient}>
        <BrowserRouter>
          <AuthProvider>
            <App />
            <Toaster
              position="top-right"
              containerStyle={{ top: "max(1rem, env(safe-area-inset-top))" }}
              toastOptions={{ style: { background: "rgb(var(--surface))", color: "rgb(var(--text-primary))" } }}
            />
          </AuthProvider>
        </BrowserRouter>
      </QueryClientProvider>
    </ErrorBoundary>
  </React.StrictMode>
);
