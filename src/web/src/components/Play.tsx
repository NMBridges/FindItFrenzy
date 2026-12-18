import { AnimatePresence, motion, useIsPresent } from "framer-motion";
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { useCameras } from "../call/camera";
import { attachLocal, attachRemote } from "../call/session";
import { FlipCamera } from "./FlipCamera";
import { useFrame, useOutline } from "../queries";
import type { Game, RoundResult, ScanFrame, ScanMark } from "../types";
import { TimePicker } from "./TimePicker";
import { VictoryFrame } from "./VictoryFrame";

const DISPLAY: "border" | "dots" | "timestamp" | "none" = "timestamp";
const PENDING = "#5b3f8f";
const MISS = "#d6c4f5";
const OBJECT_HIT = "#66d13c";
const NSFW_HIT = "#ff4d6a";
const WINDOW_US = 4_000_000;
const RESPONSE_US = 500_000;
// Match the scanner: a find is OBJECT_HITS object hits inside the last OBJECT_WINDOW scans.
const HIT_LEVELS = 3;
const SCAN_WINDOW = 5;

type PlayProps = {
  game: Game;
  userId: string;
  result: RoundResult | null;
  remaining: number | null;
  starting: boolean;
  rematchWaiting: boolean;
  rematchVoters: string[];
  leftIds: string[];
  warming: boolean;
  audioBlocked: boolean;
  onEnableAudio: () => void;
  onFlipCamera: () => Promise<void>;
  trace: ScanFrame[];
  onPruneTrace: (cutoff: number) => void;
  onRematch: () => void;
  onRequeue: () => void;
  onAgain: (difficulty: string) => void;
  onMenu: () => void;
};

export function Play({ game, userId, result, remaining, starting, rematchWaiting, rematchVoters, leftIds, warming, audioBlocked, onEnableAudio, onFlipCamera, trace, onPruneTrace, onRematch, onRequeue, onAgain, onMenu }: PlayProps) {
  const [tick, setTick] = useState(Date.now());
  const [difficulty, setDifficulty] = useState(game.difficulty || "medium");
  const [syncedDifficulty, setSyncedDifficulty] = useState(game.difficulty);
  if (game.difficulty && syncedDifficulty !== game.difficulty) {
    setSyncedDifficulty(game.difficulty);
    setDifficulty(game.difficulty);
  }
  const frame = useFrame(result?.frame_url);
  const outline = useOutline(result?.outline_url);
  const solo = Boolean(game.solo);
  const others = (game.participants ?? []).filter((person) => person.user_id !== userId);
  const othersHere = others.filter((person) => !leftIds.includes(person.user_id));
  const alone = !solo && (others.length > 0 ? othersHere.length === 0 : leftIds.length > 0);
  const otherRequested = rematchVoters.some((id) => id !== userId && !leftIds.includes(id));
  // A duel keeps the opponent's card after they leave. With several others, those who left are dropped.
  const tiles = others.length > 1 ? othersHere : others;
  const columns = Math.min(3, Math.ceil(Math.sqrt(tiles.length + 1)));
  const rows = Math.ceil((tiles.length + 1) / columns);
  const crowded = !solo && tiles.length > 1;
  const deadlineAt = game.live && game.deadline_at ? game.deadline_at : null;
  const startsAt = !game.live && !result && game.starts_at ? game.starts_at : null;
  const [syncedDeadline, setSyncedDeadline] = useState(deadlineAt);
  const [syncedStart, setSyncedStart] = useState(startsAt);
  if (syncedDeadline !== deadlineAt) {
    setSyncedDeadline(deadlineAt);
    setTick(Date.now());
  }
  if (syncedStart !== startsAt) {
    setSyncedStart(startsAt);
    setTick(Date.now());
  }
  useEffect(() => {
    if (!deadlineAt && !startsAt) return undefined;
    const timer = window.setInterval(() => setTick(Date.now()), 250);
    return () => window.clearInterval(timer);
  }, [deadlineAt, startsAt]);
  const count = startsAt ? Math.ceil((Date.parse(startsAt) - tick) / 1000) : null;
  const deadline = game.deadline_at ? Math.max(0, Math.ceil((Date.parse(game.deadline_at) - tick) / 1000)) : null;
  const showCountdown = count != null && count > 0 && !game.live && !result;
  const connecting = !game.live && !result && !game.starts_at;
  const showClock = Boolean(game.live && deadline != null && !result);
  const showTrace = Boolean(game.live || result);
  const border = useBorderColor(trace, DISPLAY === "border" && showTrace, Boolean(result), onPruneTrace);
  const { mirror } = useCameras();
  const localVideo = useRef<HTMLVideoElement | null>(null);
  const [feedReady, setFeedReady] = useState(false);
  const bindLocal = useCallback((node: HTMLVideoElement | null) => {
    localVideo.current = node;
    attachLocal(node);
  }, []);
  useEffect(() => {
    const node = localVideo.current;
    if (!node) return undefined;
    const mark = () => {
      if (node.videoWidth > 0 && node.videoHeight > 0) setFeedReady(true);
    };
    mark();
    node.addEventListener("loadedmetadata", mark);
    node.addEventListener("resize", mark);
    return () => {
      node.removeEventListener("loadedmetadata", mark);
      node.removeEventListener("resize", mark);
    };
  }, []);
  const measuring = solo && !feedReady;
  const present = useIsPresent();
  const settle = {
    initial: false,
    animate: present ? { y: 0, scale: 1 } : { y: 14, scale: 0.985 },
    transition: { duration: 0.26, ease: "easeIn" },
  } as const;
  // A find ends before its picture is uploaded. The modal is up immediately, and the picture fills in
  // when the victory event arrives. Any other win is someone else leaving or being removed.
  const found = result?.end_reason === "found";
  // The picture is uploaded after the round ends, then fetched. Keep its place until it arrives.
  const awaitingPicture = Boolean(found && !frame.data && !frame.isError);
  const verdict = found
    ? result?.you_won ? "You found it!" : "They found it!"
    : result?.end_reason === "timeout" ? "Time’s up!" : result?.you_won ? "You win!" : "Round over";
  const verdictNote = !found && result?.you_won
    ? others.length > 1
      ? "Everyone else left the game."
      : result.end_reason === "kicked" ? "Your opponent was removed." : "Your opponent left the game."
    : null;
  const actions = (
    <div className="result-actions">
      <div className="again">
        {solo ? (
          <>
            <ActionButton disabled={starting} onClick={() => onAgain(difficulty)}>Play again</ActionButton>
            <TimePicker value={difficulty} onChange={setDifficulty} />
          </>
        ) : (
          <>
            <ActionButton disabled={rematchWaiting || alone} dot={otherRequested} onClick={onRematch}>
              {rematchWaiting ? "Waiting" : "Rematch"}
            </ActionButton>
            {game.kind === "open" ? null : <ActionButton onClick={onRequeue}>Requeue</ActionButton>}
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
        <div
          className={solo ? "videos solo" : crowded ? "videos many" : "videos"}
          style={crowded ? { "--cols": columns, "--rows": rows } as CSSProperties : undefined}
        >
          <div
            className={
              measuring
                ? "video-card self measuring"
                : DISPLAY === "border" && showTrace
                  ? "video-card self scan-border"
                  : "video-card self"
            }
            style={DISPLAY === "border" && showTrace ? { "--scan-border": border } as CSSProperties : undefined}
          >
            <video ref={bindLocal} className={mirror ? "mirror" : undefined} autoPlay playsInline muted />
            <FlipCamera onFlip={onFlipCamera} />
            {DISPLAY === "timestamp" && showTrace ? (
              <HitPill frames={trace} frozen={Boolean(result)} onPrune={onPruneTrace} />
            ) : null}
            <span>You</span>
          </div>
          {solo ? null : (
            <div className="peers">
              {tiles.length ? tiles.map((person) => (
                <div key={person.user_id} className="video-card">
                  <video ref={attachRemote(person.user_id)} autoPlay playsInline />
                  <span>{person.display_name || "Player"}</span>
                </div>
              )) : (
                <div className="video-card">
                  <span>Player</span>
                </div>
              )}
            </div>
          )}
          <AnimatePresence>
            {warming ? <WarmingOverlay key="warming" /> : connecting ? <ConnectingOverlay key="connecting" /> : null}
            {showCountdown && count != null ? <CountdownOverlay key="countdown" value={count} /> : null}
          </AnimatePresence>
          {showClock ? <p className="clock">{deadline}</p> : null}
          {audioBlocked && !solo ? (
            <button type="button" className="enable-audio" onClick={onEnableAudio}>Turn on sound</button>
          ) : null}
        </div>
        {DISPLAY === "dots" && showTrace ? <ScanDots frames={trace} frozen={Boolean(result)} solo={solo} onPrune={onPruneTrace} /> : null}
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
        {result && present ? (
          <motion.div
            className="overlay"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.2 }}
          >
            <motion.div
              className={frame.data || awaitingPicture ? "card result" : "card result plain"}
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
                {verdict}
              </motion.h2>
              {verdictNote ? <p className="verdict-note muted">{verdictNote}</p> : null}
              {frame.data ? (
                <VictoryFrame
                  frame={frame.data}
                  outline={outline.data ?? null}
                  found={result.you_won ? result.target || game.target : undefined}
                  article={result.target ? result.target_article : game.target_article}
                  grayscale={!result.you_won}
                />
              ) : awaitingPicture ? (
                <div className="victory loading" role="status">
                  <motion.p
                    animate={{ opacity: [0.45, 1, 0.45] }}
                    transition={{ duration: 1.5, repeat: Infinity, ease: "easeInOut" }}
                  >
                    Loading image…
                  </motion.p>
                </div>
              ) : null}
              {actions}
            </motion.div>
          </motion.div>
        ) : null}
      </AnimatePresence>
    </section>
  );
}

function answeredColor(frame: ScanFrame): string | null {
  if (frame.nsfw === "hit") return NSFW_HIT;
  if (frame.object === "hit") return OBJECT_HIT;
  if (frame.object === "miss" || frame.nsfw === "miss") return MISS;
  return null;
}

function borderColor(frames: ScanFrame[], now: number): string {
  let latest: ScanFrame | null = null;
  for (const frame of frames) {
    if (now - frame.ts > RESPONSE_US || answeredColor(frame) === null) continue;
    if (latest === null || frame.ts > latest.ts) latest = frame;
  }
  return latest === null ? PENDING : answeredColor(latest) || PENDING;
}

function useBorderColor(frames: ScanFrame[], enabled: boolean, frozen: boolean, onPrune: (cutoff: number) => void) {
  const [color, setColor] = useState(PENDING);
  const frozenAt = useRef(0);
  const prune = useRef(onPrune);
  prune.current = onPrune;
  useEffect(() => {
    if (!enabled) return undefined;
    const at = () => {
      if (!frozen) {
        frozenAt.current = 0;
        return Date.now() * 1000;
      }
      if (frozenAt.current === 0) frozenAt.current = Date.now() * 1000;
      return frozenAt.current;
    };
    const tick = () => {
      const now = at();
      setColor(borderColor(frames, now));
      if (!frozen) prune.current(now - RESPONSE_US);
    };
    tick();
    if (frozen) return undefined;
    const timer = window.setInterval(tick, 100);
    return () => window.clearInterval(timer);
  }, [frames, enabled, frozen]);
  return color;
}

function markColor(channel: "object" | "nsfw", mark: ScanMark) {
  if (mark === "hit") return channel === "object" ? OBJECT_HIT : NSFW_HIT;
  if (mark === "miss") return MISS;
  return PENDING;
}

function placeColumns(track: HTMLDivElement | null, nodes: Map<number, HTMLDivElement>, now: number) {
  const width = track?.clientWidth ?? 0;
  for (const [ts, el] of nodes) {
    if (!el.isConnected) {
      nodes.delete(ts);
      continue;
    }
    const span = Math.max(0, width - el.offsetWidth);
    const x = 1 - (now - ts) / WINDOW_US;
    el.style.transform = `translateX(${x * span}px)`;
  }
}

function recentObjectHits(frames: ScanFrame[], window: number): number {
  let hits = 0;
  let seen = 0;
  for (let i = frames.length - 1; i >= 0 && seen < window; i -= 1) {
    const mark = frames[i].object;
    if (mark !== "hit" && mark !== "miss") continue;
    seen += 1;
    if (mark === "hit") hits += 1;
  }
  return hits;
}

function windowCutoff(frames: ScanFrame[], window: number): number | null {
  let seen = 0;
  for (let i = frames.length - 1; i >= 0; i -= 1) {
    const mark = frames[i].object;
    if (mark !== "hit" && mark !== "miss") continue;
    seen += 1;
    if (seen === window) return frames[i].ts;
  }
  return null;
}

function HitPill({ frames, frozen, onPrune }: { frames: ScanFrame[]; frozen: boolean; onPrune: (cutoff: number) => void }) {
  const prune = useRef(onPrune);
  prune.current = onPrune;
  const hits = Math.min(HIT_LEVELS, recentObjectHits(frames, SCAN_WINDOW));
  useEffect(() => {
    if (frozen) return;
    const cutoff = windowCutoff(frames, SCAN_WINDOW);
    if (cutoff != null) prune.current(cutoff);
  }, [frames, frozen]);
  return (
    <div className="hit-pill" role="img" aria-label={`${hits} of ${HIT_LEVELS} hits in the last ${SCAN_WINDOW} scans`}>
      {Array.from({ length: HIT_LEVELS }, (_, index) => {
        const fromBottom = HIT_LEVELS - 1 - index;
        return <div key={fromBottom} className={fromBottom < hits ? "hit-split on" : "hit-split"} />;
      })}
    </div>
  );
}

function ScanDots({ frames, frozen, solo, onPrune }: { frames: ScanFrame[]; frozen: boolean; solo: boolean; onPrune: (cutoff: number) => void }) {
  const track = useRef<HTMLDivElement>(null);
  const nodes = useRef(new Map<number, HTMLDivElement>());
  const frozenAt = useRef(0);
  const prune = useRef(onPrune);
  prune.current = onPrune;

  const bind = useCallback((node: HTMLDivElement | null) => {
    if (node) {
      nodes.current.set(Number(node.dataset.ts), node);
      return;
    }
    for (const [ts, el] of nodes.current) {
      if (!el.isConnected) nodes.current.delete(ts);
    }
  }, []);

  useLayoutEffect(() => {
    const now = frozen ? frozenAt.current || Date.now() * 1000 : Date.now() * 1000;
    if (frozen) frozenAt.current = now;
    else frozenAt.current = 0;
    placeColumns(track.current, nodes.current, now);
  }, [frames, frozen]);

  useEffect(() => {
    if (frozen) return undefined;
    let raf = 0;
    let prunedAt = 0;
    const tick = () => {
      const now = Date.now() * 1000;
      placeColumns(track.current, nodes.current, now);
      if (now - prunedAt >= 200_000) {
        prunedAt = now;
        prune.current(now - WINDOW_US);
      }
      raf = window.requestAnimationFrame(tick);
    };
    raf = window.requestAnimationFrame(tick);
    return () => window.cancelAnimationFrame(raf);
  }, [frames, frozen]);

  return (
    <div className={solo ? "scan-strip solo" : "scan-strip"} aria-hidden="true">
      <div className="scan-track" ref={track}>
        {frames.map((frame) => (
          <div key={frame.ts} className="scan-column" data-ts={frame.ts} ref={bind}>
            <span className="scan-dot" style={{ background: markColor("object", frame.object) }} />
            <span className="scan-dot" style={{ background: markColor("nsfw", frame.nsfw) }} />
          </div>
        ))}
      </div>
    </div>
  );
}

type ActionButtonProps = {
  disabled?: boolean;
  dot?: boolean;
  onClick: () => void;
  children: ReactNode;
};

function ActionButton({ disabled, dot, onClick, children }: ActionButtonProps) {
  return (
    <motion.button
      type="button"
      className="action primary"
      disabled={disabled}
      onClick={onClick}
      whileHover={disabled ? undefined : { y: -2 }}
      whileTap={disabled ? undefined : { scale: 0.97 }}
    >
      {dot ? <span className="rematch-dot" role="img" aria-label="Opponent requested a rematch" /> : null}
      <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M21 12a9 9 0 1 1-2.64-6.36" />
        <path d="M21 3v6h-6" />
      </svg>
      {children}
    </motion.button>
  );
}

const WARM_SECONDS = 22;
const RING_RADIUS = 28;
const RING_LENGTH = 2 * Math.PI * RING_RADIUS;

function WarmingOverlay() {
  return (
    <motion.div
      className="video-overlay"
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      exit={{ opacity: 0 }}
    >
      <div className="warming">
        <motion.p
          className="connecting"
          animate={{ opacity: [0.4, 1, 0.4] }}
          transition={{ duration: 1.5, repeat: Infinity, ease: "easeInOut" }}
        >
          Preparing game...
        </motion.p>
        <svg className="warming-ring" viewBox="0 0 72 72" aria-hidden="true">
          <circle className="warming-ring-track" cx="36" cy="36" r={RING_RADIUS} />
          <motion.circle
            className="warming-ring-arc"
            cx="36"
            cy="36"
            r={RING_RADIUS}
            strokeDasharray={RING_LENGTH}
            initial={{ strokeDashoffset: RING_LENGTH }}
            animate={{ strokeDashoffset: 0 }}
            transition={{ duration: WARM_SECONDS, ease: "linear" }}
          />
        </svg>
      </div>
    </motion.div>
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
