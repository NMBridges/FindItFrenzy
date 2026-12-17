import { AnimatePresence, MotionConfig, motion } from "framer-motion";
import { useEffect, useRef, useState } from "react";
import type { UseMutationResult } from "@tanstack/react-query";
import type { Session } from "../types";
import type { LegalPage } from "./Legal";

type AuthProps = {
  login: UseMutationResult<Session, Error, { email: string; password: string }>;
  register: UseMutationResult<Session, Error, { email: string; password: string; name: string }>;
  onReset: () => void;
  onClose: () => void;
  onLegal: (page: LegalPage) => void;
};

type Mode = "register" | "login";

const copy = {
  register: {
    title: "Create your account",
    blurb: "Keep your rating, wins and losses on the leaderboard.",
    submit: "Create account",
    busy: "Creating account…",
    other: "Already have an account?",
    otherAction: "Log in",
  },
  login: {
    title: "Welcome back",
    blurb: "Log in to pick up where you left off.",
    submit: "Log in",
    busy: "Logging in…",
    other: "New here?",
    otherAction: "Create an account",
  },
} as const;

export function Auth({ login, register, onReset, onClose, onLegal }: AuthProps) {
  const [mode, setMode] = useState<Mode>("register");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [name, setName] = useState("");
  const nameInput = useRef<HTMLInputElement>(null);
  const emailInput = useRef<HTMLInputElement>(null);
  const pending = login.isPending || register.isPending;
  const error = mode === "login" ? login.error : register.error;
  const text = copy[mode];

  useEffect(() => {
    (mode === "register" ? nameInput : emailInput).current?.focus({ preventScroll: true });
  }, [mode]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  return (
    <MotionConfig reducedMotion="user">
      <motion.div
        className="overlay"
        initial={{ opacity: 0 }}
        animate={{ opacity: 1 }}
        exit={{ opacity: 0 }}
        transition={{ duration: 0.18, ease: "easeOut" }}
        onMouseDown={(event) => {
          if (event.target === event.currentTarget) onClose();
        }}
      >
        <motion.form
          className="auth"
          role="dialog"
          aria-modal="true"
          aria-labelledby="auth-title"
          initial={{ opacity: 0, y: 14 }}
          animate={{ opacity: 1, y: 0 }}
          exit={{ opacity: 0, y: 8 }}
          transition={{ duration: 0.22, ease: "easeOut" }}
          onSubmit={(event) => {
            event.preventDefault();
            onReset();
            if (mode === "login") login.mutate({ email, password });
            else register.mutate({ email, password, name });
          }}
        >
          <button type="button" className="auth-close" onClick={onClose} aria-label="Close">
            <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" aria-hidden="true">
              <path d="M6 6l12 12M18 6L6 18" />
            </svg>
          </button>
          <div className="auth-head">
            <h2 id="auth-title">{text.title}</h2>
            <p className="muted">{text.blurb}</p>
          </div>
          <div className="auth-fields">
            <AnimatePresence initial={false}>
              {mode === "register" ? (
                <motion.div
                  key="name"
                  className="auth-collapse"
                  initial={{ height: 0, opacity: 0 }}
                  animate={{ height: "auto", opacity: 1 }}
                  exit={{ height: 0, opacity: 0 }}
                  transition={{ duration: 0.2, ease: "easeOut" }}
                >
                  <label className="field">
                    <span>Display name</span>
                    <input
                      ref={nameInput}
                      value={name}
                      onChange={(event) => setName(event.target.value)}
                      autoComplete="nickname"
                      maxLength={16}
                      required
                    />
                  </label>
                </motion.div>
              ) : null}
            </AnimatePresence>
            <label className="field">
              <span>Email</span>
              <input
                ref={emailInput}
                type="email"
                value={email}
                onChange={(event) => setEmail(event.target.value)}
                autoComplete="email"
                required
              />
            </label>
            <label className="field">
              <span>Password</span>
              <input
                type="password"
                value={password}
                onChange={(event) => setPassword(event.target.value)}
                autoComplete={mode === "login" ? "current-password" : "new-password"}
                required
              />
            </label>
          </div>
          {error ? <p className="auth-error" role="alert">{error.message}</p> : null}
          <button type="submit" className="auth-submit" disabled={pending}>
            {pending ? text.busy : text.submit}
          </button>
          {mode === "register" ? (
            <p className="auth-switch auth-legal muted">
              By signing up you agree to our{" "}
              <button type="button" onClick={() => onLegal("privacy")}>Privacy Policy</button>
              {" "}and{" "}
              <button type="button" onClick={() => onLegal("terms")}>Terms of Service</button>.
            </p>
          ) : null}
          <p className="auth-switch muted">
            {text.other}{" "}
            <button type="button" onClick={() => setMode(mode === "login" ? "register" : "login")}>
              {text.otherAction}
            </button>
          </p>
        </motion.form>
      </motion.div>
    </MotionConfig>
  );
}
