import { useEffect, useRef } from "react";

/**
 * Keeps the selected tab visible in a horizontally scrolling tab strip.
 *
 * Report and accounting strips are wider than the screen on phones and on
 * laptops, so a deep link like `?tab=landlord` used to open with the active
 * tab hidden off to the right. Scrolls the strip only — never the page.
 */
export function useActiveTabInView<T extends HTMLElement>(activeKey: string) {
  const ref = useRef<T>(null);
  useEffect(() => {
    let live = true;
    const reveal = () => {
      const strip = ref.current;
      const tab = strip?.querySelector<HTMLElement>('[aria-selected="true"]');
      if (!live || !strip || !tab) return;
      const s = strip.getBoundingClientRect();
      const t = tab.getBoundingClientRect();
      if (t.left < s.left || t.right > s.right) {
        strip.scrollLeft += t.left - s.left - (s.width - t.width) / 2;
      }
    };
    reveal();
    // Tab widths change once the web font loads, so measure again then.
    document.fonts?.ready.then(reveal).catch(() => {});
    return () => {
      live = false;
    };
  }, [activeKey]);
  return ref;
}
