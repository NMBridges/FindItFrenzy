import { AnimatePresence, motion, useIsPresent } from "framer-motion";
import { useEffect, useState } from "react";
import { attachLocal, attachRemote } from "../call/session";
import { useFrame, useOutline } from "../queries";
import type { Game, RoundResult } from "../types";
import { VictoryFrame } from "./VictoryFrame";

type PlayProps = {
  game: Game;
  result: RoundResult | null;
  remaining: number | null;
  onRequeue: () => void;
  onMenu: () => void;
};

export function Play({ game, result, remaining, onRequeue, onMenu }: PlayProps) {
  const [tick, setTick] = useState(Date.now());
  const [count, setCount] = useState<number | null>(null);
  const frame = useFrame(result?.frame_url);
  const outline = useOutline(result?.outline_url);
  const solo = Boolean(game.solo);
  const deadlineAt = game.live && game.deadline_at ? game.deadline_at : null;
  const [syncedDeadline, setSyncedDeadline] = useState(deadlineAt);
  if (syncedDeadline !== deadlineAt) {
    setSyncedDeadline(deadlineAt);
    setTick(Date.now());
  }
  useEffect(() => {
    if (!solo || !deadlineAt) return undefined;
    const timer = window.setInterval(() => setTick(Date.now()), 250);
    return () => window.clearInterval(timer);
  }, [solo, deadlineAt]);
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
  }, [game.countdown_seconds, game.live, game.game_id]);
  const deadline = game.deadline_at ? Math.max(0, Math.ceil((Date.parse(game.deadline_at) - tick) / 1000)) : null;
  const showCountdown = count != null && !game.live && !result;
  const connecting = !game.live && !result && !game.countdown_seconds;
  const showClock = Boolean(game.live && solo && deadline != null && !result);
  const present = useIsPresent();
  const settle = {
    initial: false,
    animate: present ? { y: 0, scale: 1 } : { y: 14, scale: 0.985 },
    transition: { duration: 0.26, ease: "easeIn" },
  } as const;
  return (
    <section className="stage">
      <motion.div className="stage-main" {...settle}>
        <p className="target">{game.live ? `Find a ${game.target}` : "Get ready"}</p>
        <div className={solo ? "videos solo" : "videos"}>
          <div className="video-card">
            <video ref={attachLocal} autoPlay playsInline muted />
            <span>You</span>
          </div>
          {solo ? null : (
            <div className="video-card">
              <video ref={attachRemote} autoPlay playsInline />
              <span>{game.opponent_name || "Opponent"}</span>
            </div>
          )}
          <AnimatePresence>
            {connecting ? <ConnectingOverlay key="connecting" /> : null}
            {showCountdown && count != null ? <CountdownOverlay key="countdown" value={count} /> : null}
          </AnimatePresence>
          {showClock ? <p className="clock">{deadline}</p> : null}
        </div>
      </motion.div>
      <motion.aside className="stage-bar" {...settle}>
        {game.live ? (
          solo ? <p className="muted">{game.difficulty}</p> : <p className="muted">First to show the object wins.</p>
        ) : game.countdown_seconds ? (
          <p className="muted">Get ready</p>
        ) : (
          <p className="muted">Waiting for the call</p>
        )}
        {result ? (
          <div className="row">
            <p>{result.you_kicked ? "You were removed for NSFW content." : result.you_won ? "You won." : result.end_reason === "timeout" ? "Time ran out." : "You lost."}</p>
            {result.rating_before != null && result.rating_after != null ? (
              <p className="muted">{result.rating_before} → {result.rating_after}</p>
            ) : null}
            {remaining != null ? <p className="muted">{remaining}s left in this room</p> : null}
            <ResultActions onRequeue={onRequeue} onMenu={onMenu} />
          </div>
        ) : null}
      </motion.aside>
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
              <VictoryFrame frame={frame.data} outline={outline.data ?? null} />
              <ResultActions onRequeue={onRequeue} onMenu={onMenu} />
            </motion.div>
          </motion.div>
        ) : null}
      </AnimatePresence>
    </section>
  );
}

function ResultActions({ onRequeue, onMenu }: { onRequeue: () => void; onMenu: () => void }) {
  return (
    <div className="result-actions">
      <motion.button
        type="button"
        className="action primary"
        onClick={onRequeue}
        whileHover={{ y: -2 }}
        whileTap={{ scale: 0.97 }}
      >
        <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M21 12a9 9 0 1 1-2.64-6.36" />
          <path d="M21 3v6h-6" />
        </svg>
        Requeue
      </motion.button>
      <motion.button
        type="button"
        className="action quiet"
        onClick={onMenu}
        whileHover={{ y: -2 }}
        whileTap={{ scale: 0.97 }}
      >
        <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M3 11l9-8 9 8" />
          <path d="M5 10v10h14V10" />
        </svg>
        Return to menu
      </motion.button>
    </div>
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
