import { AnimatePresence, motion } from "framer-motion";
import { useEffect, useRef, useState } from "react";

const DIFFICULTIES = [
  { value: "easy", label: "Easy", seconds: 120 },
  { value: "medium", label: "Medium", seconds: 60 },
  { value: "hard", label: "Hard", seconds: 30 },
  { value: "impossible", label: "Impossible", seconds: 15 },
];

const menuMotion = {
  closed: { opacity: 0, y: 6, scale: 0.96 },
  open: { opacity: 1, y: 0, scale: 1, transition: { duration: 0.16, ease: "easeOut", staggerChildren: 0.03 } },
} as const;

const optionMotion = {
  closed: { opacity: 0, x: -6 },
  open: { opacity: 1, x: 0 },
};

export function TimePicker({
  value,
  onChange,
  variant = "clock",
  active = false,
  onOpen,
  label = "Solo time limit",
  placement = "up",
}: {
  value: string;
  onChange: (value: string) => void;
  variant?: "clock" | "filter";
  active?: boolean;
  onOpen?: () => void;
  label?: string;
  placement?: "up" | "down";
}) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const current = DIFFICULTIES.find((option) => option.value === value) ?? DIFFICULTIES[1];
  useEffect(() => {
    if (!open) return undefined;
    const onPointer = (event: PointerEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      setOpen(false);
      trigger.current?.focus();
    };
    document.addEventListener("pointerdown", onPointer);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("pointerdown", onPointer);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);
  useEffect(() => {
    if (variant === "filter" && !active) setOpen(false);
  }, [active, variant]);
  return (
    <div className="time-picker" ref={root}>
      <button
        ref={trigger}
        type="button"
        className={variant === "filter" ? "filter" : "secondary time-button"}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-pressed={variant === "filter" ? active : undefined}
        aria-label={variant === "filter" ? (active ? `Solo, ${current.label}, ${current.seconds} seconds` : "Solo") : `${label}: ${current.label}, ${current.seconds} seconds`}
        onClick={() => {
          onOpen?.();
          setOpen((shown) => (variant === "filter" && !active ? true : !shown));
        }}
      >
        {variant === "filter" ? (
          <>Solo{active ? <span className="filter-aside"> | {current.seconds}s</span> : null}</>
        ) : (
          <>
            <ClockIcon />
            <span className="time-value">
              <AnimatePresence mode="wait" initial={false}>
                <motion.span
                  key={current.seconds}
                  initial={{ y: 8, opacity: 0 }}
                  animate={{ y: 0, opacity: 1 }}
                  exit={{ y: -8, opacity: 0 }}
                  transition={{ duration: 0.12 }}
                >
                  {current.seconds}s
                </motion.span>
              </AnimatePresence>
            </span>
            <motion.svg
              viewBox="0 0 24 24"
              width="16"
              height="16"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
              aria-hidden="true"
              animate={{ rotate: open === (placement === "down") ? 0 : 180 }}
              transition={{ duration: 0.2 }}
            >
              <path d="M6 15l6-6 6 6" />
            </motion.svg>
          </>
        )}
      </button>
      <AnimatePresence>
        {open ? (
          <motion.div
            className={placement === "down" ? "time-menu down" : "time-menu"}
            role="menu"
            aria-label={label}
            variants={menuMotion}
            initial="closed"
            animate="open"
            exit="closed"
          >
            {DIFFICULTIES.map((option) => (
              <motion.button
                key={option.value}
                type="button"
                role="menuitemradio"
                aria-checked={option.value === value && (variant !== "filter" || active)}
                variants={optionMotion}
                onClick={() => {
                  onChange(option.value);
                  setOpen(false);
                  trigger.current?.focus();
                }}
              >
                {option.label}
                <span className="time-option">{option.seconds}s</span>
              </motion.button>
            ))}
          </motion.div>
        ) : null}
      </AnimatePresence>
    </div>
  );
}

function ClockIcon() {
  return (
    <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <circle cx="12" cy="12" r="9" />
      <path d="M12 7v5l3 2" />
    </svg>
  );
}
