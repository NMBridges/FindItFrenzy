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

function title(lobby: LobbySummary) {
  const others = lobby.members.filter(Boolean);
  if (lobby.kind === "open") return others.length ? `Open lobby with ${others.join(", ")}` : "Open lobby";
  if (lobby.kind === "solo") return "Solo";
  return others.length ? `Duel with ${others.join(", ")}` : "Duel";
}

function detail(lobby: LobbySummary) {
  const parts = [lobby.status === "playing" ? "Round in progress" : "Between rounds"];
  if (lobby.kind === "solo" && lobby.difficulty) {
    parts.push(lobby.difficulty.charAt(0).toUpperCase() + lobby.difficulty.slice(1));
  }
  parts.push(`${lobby.rounds} ${lobby.rounds === 1 ? "round" : "rounds"}`);
  const created = Date.parse(lobby.created_at);
  if (!Number.isNaN(created)) parts.push(`Started ${new Date(created).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}`);
  return parts.join(" · ");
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
            <p className="muted">Lobbies you belong to that are still open.</p>
          </div>
          <div className="solo-row">
            <button
              type="button"
              className="secondary lobby-create"
              disabled={create.isPending}
              onClick={() => {
                create.reset();
                create.mutate(difficulty);
              }}
            >
              {create.isPending ? "Creating…" : "Create lobby"}
            </button>
            <TimePicker value={difficulty} onChange={setDifficulty} label="Round time limit" />
          </div>
          {create.isError ? (
            <p className="auth-error" role="alert">
              {create.error instanceof Error ? create.error.message : "Could not create the lobby."}
            </p>
          ) : null}
          {lobbies.isPending ? <p className="muted">Loading…</p> : null}
          {lobbies.isError ? (
            <p className="auth-error" role="alert">
              {lobbies.error instanceof Error ? lobbies.error.message : "Could not load your lobbies."}
            </p>
          ) : null}
          {lobbies.isSuccess && !rows.length ? <p className="muted">You are not in any open lobbies.</p> : null}
          {rows.length ? (
            <ul className="lobby-list">
              {rows.map((lobby) => (
                <LobbyRow key={lobby.lobby_id} lobby={lobby} onConnect={onConnect} />
              ))}
            </ul>
          ) : null}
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

  return (
    <li>
      <strong>{title(lobby)}</strong>
      <span className="muted">{detail(lobby)}</span>
      {lobby.kind === "open" ? (
        <div className="lobby-link">
          <input
            readOnly
            value={lobbyLink(lobby.lobby_id)}
            aria-label="Lobby link"
            onFocus={(event) => event.currentTarget.select()}
          />
          <button type="button" className="secondary" onClick={() => void copy()}>{copied ? "Copied" : "Copy"}</button>
        </div>
      ) : null}
      <div className="lobby-actions">
        <button type="button" onClick={() => onConnect(lobby)}>Connect</button>
      </div>
    </li>
  );
}
