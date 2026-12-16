import { AnimatePresence, MotionConfig, motion } from "framer-motion";
import { useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import type { Profile } from "../types";

type HeaderProps = {
  user: Profile | null;
  wordmark: boolean;
  onBack?: () => void;
  onHome: () => void;
  onBoard: () => void;
  onProfile: () => void;
  onAccount: () => void;
  onLobbies: () => void;
};

type Action = {
  key: string;
  label: string;
  icon: ReactNode;
  onClick: () => void;
};

const menuMotion = {
  closed: { opacity: 0, y: -6, scale: 0.96 },
  open: { opacity: 1, y: 0, scale: 1, transition: { duration: 0.16, ease: "easeOut" } },
} as const;

export function Header({ user, wordmark, onBack, onHome, onBoard, onProfile, onAccount, onLobbies }: HeaderProps) {
  const account = user?.kind === "account";
  const actions: Action[] = [
    ...(account ? [{ key: "lobbies", label: "View lobbies", icon: <LobbiesIcon />, onClick: onLobbies }] : []),
    { key: "board", label: "Leaderboard", icon: <BoardIcon />, onClick: onBoard },
    {
      key: "profile",
      label: account ? "Profile" : "Create account",
      icon: <ProfileIcon />,
      onClick: account ? onProfile : onAccount,
    },
  ];
  const [open, setOpen] = useState(false);
  const menu = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!open) return undefined;
    const onPointer = (event: PointerEvent) => {
      if (!menu.current?.contains(event.target as Node)) setOpen(false);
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
    const wide = window.matchMedia("(min-width: 701px)");
    const close = () => {
      if (wide.matches) setOpen(false);
    };
    wide.addEventListener("change", close);
    return () => wide.removeEventListener("change", close);
  }, []);

  function choose(action: Action) {
    setOpen(false);
    action.onClick();
  }

  return (
    <header>
      <div className="header-start">
        {wordmark ? (
          <button type="button" className="home" onClick={onHome} aria-label="Find it Frenzy home">
            <img className="wordmark" src="/wordmark.svg" alt="Find it Frenzy" />
          </button>
        ) : null}
        <MotionConfig reducedMotion="user">
          <AnimatePresence initial={false}>
            {onBack ? (
              <motion.button
                key="back"
                type="button"
                className="back"
                onClick={onBack}
                initial={{ opacity: 0, x: 8 }}
                animate={{ opacity: 1, x: 0 }}
                exit={{ opacity: 0, x: 8 }}
                transition={{ duration: 0.18, ease: "easeOut" }}
              >
                <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                  <path d="M15 18l-6-6 6-6" />
                </svg>
                <span className="back-label">Back</span>
              </motion.button>
            ) : null}
          </AnimatePresence>
        </MotionConfig>
      </div>
      <div className="header-actions">
        <div className="header-bar">
          {actions.map((action) => (
            <button key={action.key} type="button" className="secondary nav" onClick={action.onClick}>
              {action.icon}
              <span className="nav-label">{action.label}</span>
            </button>
          ))}
        </div>
        <div className="header-more" ref={menu}>
          <button
            ref={trigger}
            type="button"
            className="secondary more"
            aria-label="Menu"
            aria-haspopup="menu"
            aria-expanded={open}
            onClick={() => setOpen((shown) => !shown)}
          >
            <DotsIcon />
          </button>
          <AnimatePresence>
            {open ? (
              <motion.div
                className="header-pop"
                role="menu"
                aria-label="Menu"
                variants={menuMotion}
                initial="closed"
                animate="open"
                exit="closed"
              >
                {actions.map((action) => (
                  <button key={action.key} type="button" role="menuitem" onClick={() => choose(action)}>
                    {action.icon}
                    {action.label}
                  </button>
                ))}
              </motion.div>
            ) : null}
          </AnimatePresence>
        </div>
      </div>
    </header>
  );
}

function LobbiesIcon() {
  return (
    <svg className="nav-icon" viewBox="0 0 24 24" aria-hidden="true">
      <rect x="3" y="4" width="7.5" height="16" rx="1.6" fill="none" stroke="currentColor" strokeWidth="1.6" />
      <rect x="13.5" y="4" width="7.5" height="16" rx="1.6" fill="none" stroke="currentColor" strokeWidth="1.6" />
    </svg>
  );
}

function BoardIcon() {
  return (
    <svg className="nav-icon" viewBox="0 0 24 24" aria-hidden="true">
      <rect x="1.5" y="11" width="6.2" height="10.5" rx="1.2" fill="currentColor" />
      <rect x="8.9" y="3.5" width="6.2" height="18" rx="1.2" fill="currentColor" />
      <rect x="16.3" y="14.5" width="6.2" height="7" rx="1.2" fill="currentColor" />
    </svg>
  );
}

function ProfileIcon() {
  return (
    <svg className="nav-icon" viewBox="0 0 24 24" aria-hidden="true">
      <circle cx="12" cy="12" r="10.2" fill="none" stroke="currentColor" strokeWidth="1.6" />
      <circle cx="12" cy="9.2" r="3" fill="currentColor" />
      <path d="M5.4 18.8c1.35-2.45 3.7-3.7 6.6-3.7s5.25 1.25 6.6 3.7" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
    </svg>
  );
}

function DotsIcon() {
  return (
    <svg className="nav-icon" viewBox="0 0 24 24" aria-hidden="true">
      <circle cx="6" cy="12" r="1.7" fill="currentColor" />
      <circle cx="12" cy="12" r="1.7" fill="currentColor" />
      <circle cx="18" cy="12" r="1.7" fill="currentColor" />
    </svg>
  );
}
