/**
 * Light and dark mode. Follows the device until the person picks one with the
 * toggle; their choice is then kept on that device.
 */
import { useSyncExternalStore } from "react";

const STORAGE_KEY = "willkemedge-theme";
/** Colours the phone's status bar to match the page. */
const BAR_COLOR = { light: "#F8FAFC", dark: "#020617" };

const subscribers = new Set<() => void>();

function savedTheme(): "light" | "dark" | null {
  try {
    const saved = localStorage.getItem(STORAGE_KEY);
    return saved === "light" || saved === "dark" ? saved : null;
  } catch {
    return null;
  }
}

function apply(theme: "light" | "dark"): void {
  document.documentElement.classList.toggle("dark", theme === "dark");
  document
    .querySelectorAll('meta[name="theme-color"]')
    .forEach((meta) => meta.setAttribute("content", BAR_COLOR[theme]));
  subscribers.forEach((fn) => fn());
}

/** Call before the first paint, so the page never flashes the wrong theme. */
export function initTheme(): void {
  const system = window.matchMedia("(prefers-color-scheme: dark)");
  const sync = () => apply(savedTheme() ?? (system.matches ? "dark" : "light"));
  sync();
  system.addEventListener("change", sync);
}

const isDark = () => document.documentElement.classList.contains("dark");

export function toggleTheme(): void {
  const next = isDark() ? "light" : "dark";
  try {
    localStorage.setItem(STORAGE_KEY, next);
  } catch {
    // Still switches for this visit.
  }
  apply(next);
}

export function useIsDark(): boolean {
  return useSyncExternalStore((fn) => {
    subscribers.add(fn);
    return () => subscribers.delete(fn);
  }, isDark);
}
