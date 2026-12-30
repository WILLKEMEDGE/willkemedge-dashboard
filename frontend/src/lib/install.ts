/**
 * Installing the dashboard as an app. Android and desktop Chrome/Edge hand the
 * page an install prompt to show later; iPhones have none, only Safari's
 * Share → Add to Home Screen.
 */
import { useSyncExternalStore } from "react";

interface InstallPromptEvent extends Event {
  prompt: () => Promise<void>;
  userChoice: Promise<{ outcome: "accepted" | "dismissed" }>;
}

export type InstallState = "installed" | "ready" | "ios" | "manual";

let promptEvent: InstallPromptEvent | null = null;
let justInstalled = false;
const subscribers = new Set<() => void>();
const notify = () => subscribers.forEach((fn) => fn());

export function listenForInstallPrompt(): void {
  window.addEventListener("beforeinstallprompt", (event) => {
    event.preventDefault();
    promptEvent = event as InstallPromptEvent;
    notify();
  });
  window.addEventListener("appinstalled", () => {
    promptEvent = null;
    justInstalled = true;
    notify();
  });
}

function isStandalone(): boolean {
  return (
    window.matchMedia?.("(display-mode: standalone)").matches ||
    (navigator as Navigator & { standalone?: boolean }).standalone === true
  );
}

function isIos(): boolean {
  // An iPad reports itself as a Mac; the touch screen gives it away.
  return (
    /iPhone|iPad|iPod/.test(navigator.userAgent) ||
    (/Macintosh/.test(navigator.userAgent) && navigator.maxTouchPoints > 1)
  );
}

function getState(): InstallState {
  if (justInstalled || isStandalone()) return "installed";
  if (promptEvent) return "ready";
  return isIos() ? "ios" : "manual";
}

export function useInstallState(): InstallState {
  return useSyncExternalStore((fn) => {
    subscribers.add(fn);
    return () => subscribers.delete(fn);
  }, getState);
}

export async function promptInstall(): Promise<void> {
  const event = promptEvent;
  if (!event) return;
  // The browser allows each prompt to be shown once.
  promptEvent = null;
  await event.prompt();
  await event.userChoice;
  notify();
}
