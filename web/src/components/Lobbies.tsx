import { MotionConfig, motion } from "framer-motion";
import { useEffect, useState } from "react";
import { useCreateLobby, useLobbies } from "../queries";
import type { LobbySummary } from "../types";
import { TimePicker } from "./TimePicker";

type LobbiesProps = {
  onConnect: (lobby: LobbySummary) => void;
  onClose: () => void;
};

export function lobbyLink(lobbyId: string) {
  return `${window.location.origin}${window.location.pathname}?lobby_id=${encodeURIComponent(lobbyId)}`;
}

const LIMITS: Record<string, string> = {
  easy: "120s",
  medium: "60s",
  hard: "30s",
  impossible: "15s",
};

function kindLabel(kind: string) {
  if (kind === "open") return "Open lobby";
  if (kind === "solo") return "Solo";
  return "Duel";
}

function who(lobby: LobbySummary) {
  const others = lobby.members.filter(Boolean);
  if (others.length) return others.join(", ");
  if (lobby.kind === "solo") return "";
  return "Waiting for players";
}

function meta(lobby: LobbySummary) {
  const parts: string[] = [];
  const limit = LIMITS[lobby.difficulty];
  if (limit) parts.push(limit);
  if (lobby.rounds > 0) parts.push(`${lobby.rounds} ${lobby.rounds === 1 ? "round" : "rounds"}`);
  const when = ago(lobby.created_at);
  if (when) parts.push(when);
  return parts.join(" · ");
}

function ago(iso: string) {
  const then = Date.parse(iso);
  if (Number.isNaN(then)) return "";
  const minutes = Math.max(0, Math.round((Date.now() - then) / 60000));
  if (minutes < 1) return "Just now";
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 36) return `${hours}h ago`;
  return `${Math.round(hours / 24)}d ago`;
}

export function Lobbies({ onConnect, onClose }: LobbiesProps) {
  const lobbies = useLobbies(true);
  const create = useCreateLobby();
  const [difficulty, setDifficulty] = useState("easy");
  const rows = lobbies.data?.lobbies || [];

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
        <motion.div
          className="auth lobbies"
          role="dialog"
          aria-modal="true"
          aria-labelledby="lobbies-title"
          initial={{ opacity: 0, y: 14 }}
          animate={{ opacity: 1, y: 0 }}
          exit={{ opacity: 0, y: 8 }}
          transition={{ duration: 0.22, ease: "easeOut" }}
        >
          <button type="button" className="auth-close" onClick={onClose} aria-label="Close">
            <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" aria-hidden="true">
              <path d="M6 6l12 12M18 6L6 18" />
            </svg>
          </button>
          <div className="auth-head">
            <h2 id="lobbies-title">Your lobbies</h2>
            <p className="muted">Rejoin a lobby, or start a new one.</p>
          </div>
          {lobbies.isPending ? <p className="lobby-empty">Loading…</p> : null}
          {lobbies.isError ? (
            <p className="auth-error" role="alert">
              {lobbies.error instanceof Error ? lobbies.error.message : "Could not load your lobbies."}
            </p>
          ) : null}
          {lobbies.isSuccess && !rows.length ? <p className="lobby-empty">No open lobbies yet.</p> : null}
          {rows.length ? (
            <ul className="lobby-list">
              {rows.map((lobby) => (
                <LobbyRow key={lobby.lobby_id} lobby={lobby} onConnect={onConnect} />
              ))}
            </ul>
          ) : null}
          {create.isError ? (
            <p className="auth-error" role="alert">
              {create.error instanceof Error ? create.error.message : "Could not create the lobby."}
            </p>
          ) : null}
          <div className="lobby-new">
            <button
              type="button"
              className={lobbies.isSuccess && !rows.length ? "lobby-create" : "secondary lobby-create"}
              disabled={create.isPending}
              onClick={() => {
                create.reset();
                create.mutate(difficulty);
              }}
            >
              {create.isPending ? "Creating…" : "Create lobby"}
            </button>
            <TimePicker value={difficulty} onChange={setDifficulty} label="Round time limit" placement="down" />
          </div>
        </motion.div>
      </motion.div>
    </MotionConfig>
  );
}

function LobbyRow({ lobby, onConnect }: { lobby: LobbySummary; onConnect: (lobby: LobbySummary) => void }) {
  const [copied, setCopied] = useState(false);

  async function copy() {
    try {
      await navigator.clipboard.writeText(lobbyLink(lobby.lobby_id));
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      setCopied(false);
    }
  }

  const players = who(lobby);
  const details = meta(lobby);
  const summary = [players, details].filter(Boolean).join(" · ");
  const live = lobby.status === "playing";

  return (
    <li>
      <div className="lobby-main">
        <div className="lobby-heading">
          <strong>{kindLabel(lobby.kind)}</strong>
          {live ? <span className="lobby-live">In a round</span> : null}
        </div>
        {summary ? <p className="lobby-meta">{summary}</p> : null}
      </div>
      <div className="lobby-actions">
        {lobby.kind === "open" ? (
          <button type="button" className="secondary lobby-share" onClick={() => void copy()}>
            {copied ? <CheckIcon /> : <LinkIcon />}
            {copied ? "Copied" : "Copy link"}
          </button>
        ) : null}
        <button type="button" onClick={() => onConnect(lobby)}>Connect</button>
      </div>
    </li>
  );
}

function LinkIcon() {
  return (
    <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71" />
      <path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71" />
    </svg>
  );
}

function CheckIcon() {
  return (
    <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M20 6 9 17l-5-5" />
    </svg>
  );
}
