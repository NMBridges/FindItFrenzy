import { AnimatePresence, motion } from "framer-motion";
import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useFrame, useOutline, useRounds } from "../queries";
import type { Profile as Player, RoundSummary } from "../types";
import { LegalLinks, type LegalPage } from "./Legal";
import { VictoryFrame } from "./VictoryFrame";

type ProfileProps = {
  user: Player;
  loggingOut: boolean;
  onLogout: () => void;
  onLegal: (page: LegalPage) => void;
};

const KINDS: Record<string, string> = {
  solo: "Solo",
  duel: "Duel",
};

const FILTERS = [
  { value: "", label: "All" },
  { value: "solo", label: "Solo" },
  { value: "duel", label: "Duel" },
] as const;

const SOLO_LEVELS = [
  { value: "easy", label: "Easy" },
  { value: "medium", label: "Medium" },
  { value: "hard", label: "Hard" },
  { value: "impossible", label: "Impossible" },
] as const;

export function Profile({ user, loggingOut, onLogout, onLegal }: ProfileProps) {
  const [modeFilter, setModeFilter] = useState<(typeof FILTERS)[number]["value"]>("");
  const [shownMode, setShownMode] = useState(modeFilter);
  const rounds = useRounds(true, modeFilter);
  if (!rounds.isPending && !rounds.isPlaceholderData && shownMode !== modeFilter) setShownMode(modeFilter);
  const [open, setOpen] = useState<RoundSummary | null>(null);
  const sentinel = useRef<HTMLDivElement>(null);
  const items = rounds.data?.pages.flatMap((page) => page.rounds) ?? [];
  const { hasNextPage, isFetchingNextPage, fetchNextPage } = rounds;

  useEffect(() => {
    const node = sentinel.current;
    if (!node || !hasNextPage || isFetchingNextPage || rounds.isPlaceholderData) return undefined;
    const observer = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) void fetchNextPage();
    }, { rootMargin: "240px" });
    observer.observe(node);
    return () => observer.disconnect();
  }, [hasNextPage, isFetchingNextPage, fetchNextPage, items.length, rounds.isPlaceholderData]);

  return (
    <section className="panel profile">
      <div className="profile-main">
        <h2 className="profile-name">
          <svg className="profile-icon" viewBox="0 0 24 24" aria-hidden="true">
            <circle cx="12" cy="12" r="10.2" fill="none" stroke="currentColor" strokeWidth="1.6" />
            <circle cx="12" cy="9.2" r="3" fill="currentColor" />
            <path d="M5.4 18.8c1.35-2.45 3.7-3.7 6.6-3.7s5.25 1.25 6.6 3.7" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
          </svg>
          {user.display_name}
        </h2>
        {user.duel ? (
          <div className="duel-stats">
            <p className="duel-label">Duels</p>
            <div className="stat-tiles">
              <Stat value={user.duel.rating} label="Elo" />
              <Stat value={user.duel.wins} label="Wins" />
              <Stat value={user.duel.losses} label="Losses" />
            </div>
          </div>
        ) : (
          <p className="muted">Play a ranked duel to get a rating.</p>
        )}
        <div className="duel-stats">
          <p className="duel-label">Solo</p>
          <div className="solo-stats">
            {SOLO_LEVELS.map((level) => {
              const row = user.solo?.find((item) => item.difficulty === level.value);
              return (
                <div className="solo-line" key={level.value}>
                  <span className="solo-name">{level.label}</span>
                  <span><span className="stat-value">{row?.wins ?? 0}</span> <span className="stat-name">wins</span></span>
                  <span><span className="stat-value">{row?.losses ?? 0}</span> <span className="stat-name">losses</span></span>
                </div>
              );
            })}
          </div>
        </div>
        <div className="rounds-bar">
          <h3 className="rounds-head">Recent rounds</h3>
          <div className="mode-filter" role="group" aria-label="Filter rounds by mode">
            {FILTERS.map((filter) => (
              <button
                key={filter.label}
                type="button"
                className="filter"
                aria-pressed={modeFilter === filter.value}
                onClick={() => setModeFilter(filter.value)}
              >
                {filter.label}
              </button>
            ))}
          </div>
        </div>
        <AnimatePresence mode="popLayout" initial={false}>
          <motion.div
            key={shownMode}
            className="rounds-swap"
            initial={{ opacity: 0, y: 10 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -8 }}
            transition={{ duration: 0.22, ease: "easeOut" }}
          >
            {rounds.isPending ? <p className="muted">Loading…</p> : null}
            {rounds.isError ? <p className="error">{rounds.error instanceof Error ? rounds.error.message : "Could not load rounds."}</p> : null}
            {!rounds.isPending && !rounds.isPlaceholderData && !rounds.isError && items.length === 0 ? (
              <p className="muted">{shownMode ? `No ${shownMode} rounds yet.` : "No rounds yet."}</p>
            ) : null}
            {items.length ? (
              <ul className={rounds.isPlaceholderData ? "rounds waiting" : "rounds"} aria-busy={rounds.isPlaceholderData}>
                {items.map((round) => (
                  <li key={round.round_id}>
                    <button type="button" className="round" onClick={() => { if (round.user_won) setOpen(round); }}>
                      <RoundThumb round={round} />
                      <span className="round-copy">
                        <span className="round-target">{round.target || "Round"}</span>
                        <span className="round-meta">{summary(round)}</span>
                      </span>
                      <span className="round-time">{when(round.created_at)}</span>
                    </button>
                  </li>
                ))}
              </ul>
            ) : null}
          </motion.div>
        </AnimatePresence>
        {rounds.isFetchingNextPage ? <p className="muted">Loading…</p> : null}
        <div ref={sentinel} />
      </div>
      <button type="button" className="secondary" onClick={onLogout} disabled={loggingOut}>Log out</button>
      <LegalLinks onOpen={onLegal} />
      {open ? <RoundView round={open} onClose={() => setOpen(null)} /> : null}
    </section>
  );
}

function Stat({ value, label }: { value: number; label: string }) {
  return (
    <div className="stat-tile">
      <span className="stat-value">{value}</span>
      <span className="stat-name">{label}</span>
    </div>
  );
}

function summary(round: RoundSummary) {
  const kind = KINDS[round.kind] || round.kind;
  if (round.status && round.status !== "resolved") return [kind, round.status].filter(Boolean).join(" · ");
  return [kind, round.user_won ? "Win" : "Loss"].filter(Boolean).join(" · ");
}

function RoundThumb({ round }: { round: RoundSummary }) {
  const frame = useFrame(
    round.user_won ? `/api/lobbies/${round.lobby_id}/rounds/${round.round_id}/frame` : null,
  );
  const [url, setUrl] = useState("");
  useEffect(() => {
    if (!frame.data) return undefined;
    const next = URL.createObjectURL(frame.data);
    setUrl(next);
    return () => URL.revokeObjectURL(next);
  }, [frame.data]);
  if (!url) {
    if (round.status === "resolved" && !round.user_won) return <span className="round-thumb loss">Loss</span>;
    return <span className="round-thumb" aria-hidden="true" />;
  }
  return <img className="round-thumb" src={url} alt="" />;
}

function when(value: string) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
}

function RoundView({ round, onClose }: { round: RoundSummary; onClose: () => void }) {
  const frame = useFrame(round.user_won ? `/api/lobbies/${round.lobby_id}/rounds/${round.round_id}/frame` : null);
  const outline = useOutline(round.user_won ? `/api/lobbies/${round.lobby_id}/rounds/${round.round_id}/outline` : null);
  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if (event.key === "Escape") onClose();
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  return createPortal(
    <div
      className="overlay"
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div className="card result frame-card" role="dialog" aria-modal="true" aria-labelledby="round-frame-title">
        <button type="button" className="auth-close" onClick={onClose} aria-label="Close">
          <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" aria-hidden="true">
            <path d="M6 6l12 12M18 6L6 18" />
          </svg>
        </button>
        <h2 id="round-frame-title" className="frame-title">{round.target || "Round"}</h2>
        {frame.data ? (
          <VictoryFrame
            frame={frame.data}
            outline={outline.data ?? null}
            found={round.target || undefined}
          />
        ) : frame.isError ? (
          <p className="error">{frame.error instanceof Error ? frame.error.message : "Could not load the winning frame."}</p>
        ) : (
          <p className="muted">Loading…</p>
        )}
      </div>
    </div>,
    document.body,
  );
}
