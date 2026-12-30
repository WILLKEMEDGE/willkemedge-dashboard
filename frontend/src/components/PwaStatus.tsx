import { RefreshCw, WifiOff } from "lucide-react";
import { useEffect, useState, useSyncExternalStore } from "react";
import { useRegisterSW } from "virtual:pwa-register/react";

import { Button } from "@/components/ui";

const CHECK_EVERY_MS = 60 * 60 * 1000;

function subscribeOnline(fn: () => void) {
  window.addEventListener("online", fn);
  window.addEventListener("offline", fn);
  return () => {
    window.removeEventListener("online", fn);
    window.removeEventListener("offline", fn);
  };
}

/** The "You're offline" and "Update available" notices, on every screen. */
export default function PwaStatus() {
  const online = useSyncExternalStore(subscribeOnline, () => navigator.onLine);
  const [registration, setRegistration] = useState<ServiceWorkerRegistration>();
  const {
    needRefresh: [needRefresh, setNeedRefresh],
    updateServiceWorker,
  } = useRegisterSW({ onRegisteredSW: (_url, r) => setRegistration(r) });

  // An installed app can stay open for days without a page load, which is the
  // only time the browser looks for a new version by itself.
  useEffect(() => {
    if (!registration) return;
    let last = Date.now();
    const check = () => {
      if (document.visibilityState !== "visible" || !navigator.onLine) return;
      if (Date.now() - last < CHECK_EVERY_MS) return;
      last = Date.now();
      registration.update().catch(() => undefined);
    };
    const timer = window.setInterval(check, CHECK_EVERY_MS);
    document.addEventListener("visibilitychange", check);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", check);
    };
  }, [registration]);

  return (
    // Sits above the phone's bottom bar. Only the update card takes taps.
    <div
      aria-live="polite"
      className="pointer-events-none fixed inset-x-3 bottom-[calc(7rem+env(safe-area-inset-bottom))] z-50 flex flex-col items-center gap-2 md:bottom-4"
    >
      {!online && (
        <p className="flex items-center gap-2 rounded-full bg-navy-900 px-4 py-2 text-sm font-medium text-white shadow-md">
          <WifiOff className="h-4 w-4" aria-hidden />
          You're offline. Changes can't be saved.
        </p>
      )}
      {needRefresh && (
        <div className="pointer-events-auto flex w-full max-w-md flex-wrap items-center justify-between gap-3 rounded-2xl border border-border bg-surface p-4 shadow-md">
          <div className="min-w-0 flex-1">
            <p className="text-sm font-semibold text-content">Update available</p>
            <p className="text-xs text-content-secondary">Save what you're working on first. The page will reload.</p>
          </div>
          <div className="flex gap-2">
            <Button size="sm" variant="outline" onClick={() => setNeedRefresh(false)}>Later</Button>
            <Button size="sm" onClick={() => void updateServiceWorker(true)}>
              <RefreshCw className="h-3.5 w-3.5" /> Update
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}
