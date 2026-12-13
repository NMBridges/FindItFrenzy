import { AnimatePresence, motion } from "framer-motion";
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
};

export function Play({ game, result, remaining, onRequeue }: PlayProps) {
  const [tick, setTick] = useState(Date.now());
  const [count, setCount] = useState<number | null>(null);
  const frame = useFrame(result?.frame_url);
  const outline = useOutline(result?.outline_url);
  const solo = Boolean(game.solo);
  useEffect(() => {
    if (!solo || !game.live) return undefined;
    const timer = window.setInterval(() => setTick(Date.now()), 250);
    return () => window.clearInterval(timer);
  }, [solo, game.live]);
  useEffect(() => {
    if (!game.live) {
      setCount(null);
      return undefined;
    }
    let left = 3;
    setCount(3);
    const timer = window.setInterval(() => {
      left -= 1;
      setCount(left > 0 ? left : null);
      if (left <= 0) window.clearInterval(timer);
    }, 1000);
    return () => window.clearInterval(timer);
  }, [game.live, game.game_id]);
  const deadline = game.deadline_at ? Math.max(0, Math.ceil((Date.parse(game.deadline_at) - tick) / 1000)) : null;
  const connecting = !game.live && !result;
  const showCountdown = count != null && !result;
  const showClock = Boolean(game.live && solo && deadline != null && !showCountdown && !result);
  return (
    <section className="stage">
      <div className="stage-main">
        <p className="target">{game.live && !showCountdown ? `Find a ${game.target}` : "Get ready"}</p>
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
      </div>
      <aside className="stage-bar">
        {game.live ? (
          solo ? <p className="muted">{game.difficulty}</p> : <p className="muted">First to show the object wins.</p>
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
            <button type="button" onClick={onRequeue}>Requeue</button>
          </div>
        ) : null}
      </aside>
      <AnimatePresence>
        {frame.data ? (
          <motion.div
            className="overlay"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.2 }}
          >
            <motion.div
              className="card"
              initial={{ opacity: 0, y: 28, scale: 0.96 }}
              animate={{ opacity: 1, y: 0, scale: 1 }}
              transition={{ duration: 0.45, ease: "easeOut" }}
            >
              <VictoryFrame frame={frame.data} outline={outline.data ?? null} />
              <p>{result?.you_won ? "You found it." : "They found it."}</p>
              <button type="button" onClick={onRequeue}>Requeue</button>
            </motion.div>
          </motion.div>
        ) : null}
      </AnimatePresence>
    </section>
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
