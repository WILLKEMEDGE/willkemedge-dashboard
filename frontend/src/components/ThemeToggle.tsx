import { Moon, Sun } from "lucide-react";

import { cn } from "@/lib/cn";
import { toggleTheme, useIsDark } from "@/lib/theme";

export default function ThemeToggle({ className }: { className?: string }) {
  const dark = useIsDark();
  const label = dark ? "Switch to light mode" : "Switch to dark mode";
  const Icon = dark ? Sun : Moon;
  return (
    <button
      type="button"
      onClick={toggleTheme}
      aria-label={label}
      title={label}
      className={cn(
        "flex h-9 w-9 shrink-0 items-center justify-center rounded-full text-content-secondary transition-colors hover:bg-hover hover:text-content",
        className,
      )}
    >
      <Icon className="h-[18px] w-[18px]" aria-hidden />
    </button>
  );
}
