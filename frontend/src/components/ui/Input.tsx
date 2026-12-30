import { forwardRef, type InputHTMLAttributes, type ReactNode } from "react";
import { cn } from "@/lib/cn";

interface InputProps extends InputHTMLAttributes<HTMLInputElement> {
  leftIcon?: ReactNode;
  rightIcon?: ReactNode;
}

export const Input = forwardRef<HTMLInputElement, InputProps>(
  ({ className, leftIcon, rightIcon, ...props }, ref) => {
    return (
      <div
        className={cn(
          // Same height as a md Button: 40px on phones, 36px from sm up.
          "relative flex h-10 items-center rounded-md border border-border bg-surface transition-colors sm:h-9",
          "focus-within:border-teal-600 focus-within:ring-2 focus-within:ring-ring/25",
          className
        )}
      >
        {leftIcon && (
          <span className="pointer-events-none absolute left-3 flex items-center text-content-muted">
            {leftIcon}
          </span>
        )}
        <input
          ref={ref}
          className={cn(
            "h-full w-full bg-transparent px-3 text-sm text-content placeholder:text-content-muted focus:outline-none",
            leftIcon && "pl-9",
            rightIcon && "pr-9"
          )}
          {...props}
        />
        {rightIcon && (
          <span className="pointer-events-none absolute right-3 flex items-center text-content-muted">
            {rightIcon}
          </span>
        )}
      </div>
    );
  }
);
Input.displayName = "Input";
