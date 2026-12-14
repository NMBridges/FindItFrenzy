import { AnimatePresence, motion, useIsPresent } from "framer-motion";
import { useEffect, useState, type ReactNode } from "react";
import { attachLocal, attachRemote } from "../call/session";
import { useFrame, useOutline } from "../queries";
import type { Game, RoundResult } from "../types";
import { TimePicker } from "./TimePicker";
import { VictoryFrame } from "./VictoryFrame";

type PlayProps = {
  game: Game;
  userId: string;
  result: RoundResult | null;
  remaining: number | null;
  starting: boolean;
  rematchWaiting: boolean;
  onRematch: () => void;
  onRequeue: () => void;
  onSolo: (difficulty: string) => void;
  onMenu: () => void;
};

export function Play({ game, userId, result, remaining, starting, rematchWaiting, onRematch, onRequeue, onSolo, onMenu }: PlayProps) {
  const [tick, setTick] = useState(Date.now());
  const [count, setCount] = useState<number | null>(null);
  const [difficulty, setDifficulty] = useState(game.difficulty || "medium");
  const frame = useFrame(result?.frame_url);
  const outline = useOutline(result?.outline_url);
  const solo = Boolean(game.solo);
  const others = (game.participants ?? []).filter((person) => person.user_id !== userId);
  const remoteName = others.map((person) => person.display_name).join(", ") || "Player";
  const deadlineAt = game.live && game.deadline_at ? game.deadline_at : null;
  const [syncedDeadline, setSyncedDeadline] = useState(deadlineAt);
  if (syncedDeadline !== deadlineAt) {
    setSyncedDeadline(deadlineAt);
    setTick(Date.now());
  }
  useEffect(() => {
    if (!deadlineAt) return undefined;
    const timer = window.setInterval(() => setTick(Date.now()), 250);
    return () => window.clearInterval(timer);
  }, [deadlineAt]);
  useEffect(() => {
    const seconds = game.countdown_seconds;
    if (!seconds || game.live) {
      setCount(null);
      return undefined;
    }
    let left = seconds;
    setCount(seconds);
    const timer = window.setInterval(() => {
      left -= 1;
      if (left <= 1) {
        setCount(1);
        window.clearInterval(timer);
        return;
      }
      setCount(left);
    }, 1000);
    return () => window.clearInterval(timer);
  }, [game.countdown_seconds, game.live, game.game_id, game.round_id]);
  const deadline = game.deadline_at ? Math.max(0, Math.ceil((Date.parse(game.deadline_at) - tick) / 1000)) : null;
  const showCountdown = count != null && !game.live && !result;
  const connecting = !game.live && !result && !game.countdown_seconds;
  const showClock = Boolean(game.live && deadline != null && !result);
  const present = useIsPresent();
  const settle = {
    initial: false,
    animate: present ? { y: 0, scale: 1 } : { y: 14, scale: 0.985 },
    transition: { duration: 0.26, ease: "easeIn" },
  } as const;
  const actions = (
    <div className="result-actions">
      <div className="again">
        {solo ? (
          <>
            <ActionButton disabled={starting} onClick={() => onSolo(difficulty)}>Play again</ActionButton>
            <TimePicker value={difficulty} onChange={setDifficulty} />
          </>
        ) : (
          <>
            <ActionButton disabled={rematchWaiting} onClick={onRematch}>
              {rematchWaiting ? "Waiting" : "Rematch"}
            </ActionButton>
            <ActionButton onClick={onRequeue}>Requeue</ActionButton>
          </>
        )}
      </div>
      <button type="button" className="menu-link" onClick={onMenu}>Return to menu</button>
    </div>
  );
  return (
    <section className="stage">
      <motion.div className="stage-main" {...settle}>
        <p className="target">{game.live ? `Find ${game.target_article ? `${game.target_article} ` : ""}${game.target}` : "Get ready"}</p>
        <div className={solo ? "videos solo" : "videos"}>
          <div className="video-card">
            <video ref={attachLocal} className="mirror" autoPlay playsInline muted />
            <span>You</span>
          </div>
          {solo ? null : (
            <div className="video-card">
              <video ref={attachRemote} autoPlay playsInline />
              <span>{remoteName}</span>
            </div>
          )}
          <AnimatePresence>
            {connecting ? <ConnectingOverlay key="connecting" /> : null}
            {showCountdown && count != null ? <CountdownOverlay key="countdown" value={count} /> : null}
          </AnimatePresence>
          {showClock ? <p className="clock">{deadline}</p> : null}
        </div>
      </motion.div>
      {result ? (
        <motion.aside className="stage-bar result-bar" {...settle}>
          <div className="row">
            <p>{result.you_kicked ? "You were removed for NSFW content." : result.you_won ? "You won." : result.end_reason === "timeout" ? "Time ran out." : "You lost."}</p>
            {result.rating_before != null && result.rating_after != null ? (
              <p className="muted">{result.rating_before} → {result.rating_after}</p>
            ) : null}
            {remaining != null ? <p className="muted">{remaining}s left in this room</p> : null}
          </div>
          {actions}
        </motion.aside>
      ) : null}
      <AnimatePresence>
        {frame.data && present ? (
          <motion.div
            className="overlay"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.2 }}
          >
            <motion.div
              className="card result"
              initial={{ opacity: 0, y: 28, scale: 0.96 }}
              animate={{ opacity: 1, y: 0, scale: 1 }}
              exit={{ opacity: 0, y: 24, scale: 0.92, transition: { duration: 0.2, ease: "easeIn" } }}
              transition={{ duration: 0.45, ease: "easeOut" }}
            >
              <motion.h2
                className={result?.you_won ? "verdict won" : "verdict"}
                initial={{ opacity: 0, scale: 0.6, rotate: 0 }}
                animate={{ opacity: 1, scale: 1, rotate: result?.you_won ? -2 : 0 }}
                transition={{ type: "spring", stiffness: 320, damping: 15, delay: 0.3 }}
              >
                {result?.you_won ? "You found it!" : "They found it!"}
              </motion.h2>
              <VictoryFrame
                frame={frame.data}
                outline={outline.data ?? null}
                found={result?.you_won ? result.target || game.target : undefined}
                article={result?.target ? result.target_article : game.target_article}
              />
              {actions}
            </motion.div>
          </motion.div>
        ) : null}
      </AnimatePresence>
    </section>
  );
}

type ActionButtonProps = {
  disabled?: boolean;
  onClick: () => void;
  children: ReactNode;
};

function ActionButton({ disabled, onClick, children }: ActionButtonProps) {
  return (
    <motion.button
      type="button"
      className="action primary"
      disabled={disabled}
      onClick={onClick}
      whileHover={disabled ? undefined : { y: -2 }}
      whileTap={disabled ? undefined : { scale: 0.97 }}
    >
      <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M21 12a9 9 0 1 1-2.64-6.36" />
        <path d="M21 3v6h-6" />
      </svg>
      {children}
    </motion.button>
  );
}

function ConnectingOverlay() {
  return (
    <motion.div
      className="video-overlay"
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      exit={{ opacity: 0 }}
    >
      <motion.p
        className="connecting"
        animate={{ opacity: [0.4, 1, 0.4] }}
        transition={{ duration: 1.5, repeat: Infinity, ease: "easeInOut" }}
      >
        Connecting...
      </motion.p>
    </motion.div>
  );
}

function CountdownOverlay({ value }: { value: number }) {
  return (
    <motion.div
      className="video-overlay countdown"
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      exit={{ opacity: 0 }}
    >
      <motion.span
        key={value}
        className="countdown-num"
        initial={{ scale: 0.45, opacity: 0 }}
        animate={{ scale: 1, opacity: 1 }}
        transition={{ type: "spring", stiffness: 260, damping: 18 }}
      >
        {value}
      </motion.span>
    </motion.div>
  );
}
