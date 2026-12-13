import { AnimatePresence, MotionConfig, motion } from "framer-motion";
import { useEffect, useRef, useState } from "react";

type LobbyProps = {
  status: string;
  joining: boolean;
  leaving: boolean;
  starting: boolean;
  onQueue: () => void;
  onLeave: () => void;
  onSolo: (difficulty: string) => void;
};

const DIFFICULTIES = [
  { value: "easy", label: "Easy", seconds: 120 },
  { value: "medium", label: "Medium", seconds: 60 },
  { value: "hard", label: "Hard", seconds: 30 },
  { value: "impossible", label: "Impossible", seconds: 15 },
];

const fade = {
  initial: { opacity: 0, y: 10 },
  animate: { opacity: 1, y: 0 },
  exit: { opacity: 0 },
  transition: { duration: 0.2, ease: "easeOut" },
} as const;

export function Lobby({ status, joining, leaving, starting, onQueue, onLeave, onSolo }: LobbyProps) {
  const queued = status === "Waiting for an opponent";
  return (
    <MotionConfig reducedMotion="user">
      <AnimatePresence mode="wait" initial={false}>
        {queued ? (
          <Queue key="queue" leaving={leaving} onLeave={onLeave} />
        ) : (
          <Start key="start" joining={joining} starting={starting} onQueue={onQueue} onSolo={onSolo} />
        )}
      </AnimatePresence>
    </MotionConfig>
  );
}

type StartProps = Pick<LobbyProps, "joining" | "starting" | "onQueue" | "onSolo">;

function Start({ joining, starting, onQueue, onSolo }: StartProps) {
  const [difficulty, setDifficulty] = useState("medium");
  return (
    <motion.section className="lobby" {...fade}>
      <div className="lobby-body">
        <div className="lobby-intro">
          <h1>Find it first.</h1>
          <p className="muted">
            You and an opponent are asked to find the same household object. First to show it to the camera wins.
          </p>
        </div>
        <button type="button" className="play" onClick={onQueue} disabled={joining}>Find an opponent</button>
        <p className="divider">or play solo against the clock</p>
        <div className="segments" role="radiogroup" aria-label="Solo difficulty">
          {DIFFICULTIES.map((option) => (
            <label key={option.value}>
              <input
                type="radio"
                name="difficulty"
                value={option.value}
                checked={difficulty === option.value}
                onChange={() => setDifficulty(option.value)}
              />
              {option.label}
              <small>{option.seconds}s</small>
            </label>
          ))}
        </div>
        <button type="button" className="secondary" disabled={starting} onClick={() => onSolo(difficulty)}>
          Start solo
        </button>
      </div>
    </motion.section>
  );
}

type QueueProps = Pick<LobbyProps, "leaving" | "onLeave">;

function Queue({ leaving, onLeave }: QueueProps) {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const joined = Date.now();
    const timer = window.setInterval(() => setSeconds(Math.floor((Date.now() - joined) / 1000)), 1000);
    return () => window.clearInterval(timer);
  }, []);
  return (
    <motion.section className="stage" {...fade}>
      <div className="stage-main">
        <div className="queue-head">
          <div className="queue-status">
            <p className="target" role="status">Finding an opponent<Dots /></p>
            <p className="queue-elapsed muted">{Math.floor(seconds / 60)}:{String(seconds % 60).padStart(2, "0")}</p>
          </div>
          <button type="button" className="secondary" onClick={onLeave} disabled={leaving}>Leave queue</button>
        </div>
        <div className="videos">
          <div className="video-card">
            <CameraPreview />
            <span>You</span>
          </div>
          <div className="video-card">
            <Radar />
            <span>Opponent</span>
          </div>
        </div>
      </div>
      <aside className="stage-bar">
        <p className="muted">
          You’ll both be asked to find the same object. First to show it to the camera wins.
        </p>
      </aside>
    </motion.section>
  );
}

function CameraPreview() {
  const video = useRef<HTMLVideoElement>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!navigator.mediaDevices) {
      setFailed(true);
      return undefined;
    }
    let stream: MediaStream | null = null;
    let cancelled = false;
    navigator.mediaDevices.getUserMedia({ video: true }).then(
      (media) => {
        if (cancelled) {
          media.getTracks().forEach((track) => track.stop());
          return;
        }
        stream = media;
        if (video.current) video.current.srcObject = media;
      },
      () => {
        if (!cancelled) setFailed(true);
      },
    );
    return () => {
      cancelled = true;
      stream?.getTracks().forEach((track) => track.stop());
    };
  }, []);
  if (failed) return <p className="card-note muted">Camera preview unavailable</p>;
  return <video ref={video} autoPlay playsInline muted />;
}

function Dots() {
  return (
    <span aria-hidden="true">
      {[0, 1, 2].map((dot) => (
        <motion.span
          key={dot}
          animate={{ opacity: [0.2, 1, 0.2] }}
          transition={{ duration: 1.2, repeat: Infinity, delay: dot * 0.2, ease: "easeInOut" }}
        >
          .
        </motion.span>
      ))}
    </span>
  );
}

function Radar() {
  return (
    <div className="radar" aria-hidden="true">
      {[0, 1, 2].map((ring) => (
        <motion.div
          key={ring}
          className="radar-ring"
          initial={{ scale: 0.15, opacity: 0 }}
          animate={{ scale: 1, opacity: [0, 0.6, 0] }}
          transition={{ duration: 3, repeat: Infinity, delay: ring, ease: "easeOut" }}
        />
      ))}
      <div className="radar-dot" />
    </div>
  );
}
