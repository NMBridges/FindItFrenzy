import { AnimatePresence, MotionConfig, PresenceContext, motion, type Variants } from "framer-motion";
import { useContext, useEffect, useRef, useState } from "react";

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

const introMotion: Variants = {
  hidden: {},
  shown: { transition: { staggerChildren: 0.07 } },
  gone: { opacity: 0, transition: { duration: 0.15 } },
};

const rise: Variants = {
  hidden: { opacity: 0, y: 18 },
  shown: { opacity: 1, y: 0, transition: { duration: 0.35, ease: "easeOut" } },
};

export function Lobby({ status, joining, leaving, starting, onQueue, onLeave, onSolo }: LobbyProps) {
  const queued = status === "Waiting for an opponent";
  // The parent blocks entrance animations only when the lobby arrives as part of a page slide.
  const intro = useContext(PresenceContext)?.initial !== false;
  return (
    <MotionConfig reducedMotion="user">
      <AnimatePresence mode="wait" initial={intro}>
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
    <motion.section className="lobby" variants={introMotion} initial="hidden" animate="shown" exit="gone">
      <div className="lobby-body">
        <motion.div className="lobby-intro" variants={rise}>
          <h1>Find it first.</h1>
          <p className="muted">
            You and an opponent are asked to find the same household object. First to show it to the camera wins.
          </p>
        </motion.div>
        <motion.button type="button" className="play" variants={rise} onClick={onQueue} disabled={joining}>
          Find an opponent
        </motion.button>
        <motion.p className="divider" variants={rise}>or play solo against the clock</motion.p>
        <motion.div className="solo-row" variants={rise}>
          <button type="button" className="secondary" disabled={starting} onClick={() => onSolo(difficulty)}>
            Start solo
          </button>
          <TimePicker value={difficulty} onChange={setDifficulty} />
        </motion.div>
      </div>
    </motion.section>
  );
}

const menuMotion = {
  closed: { opacity: 0, y: 6, scale: 0.96 },
  open: { opacity: 1, y: 0, scale: 1, transition: { duration: 0.16, ease: "easeOut", staggerChildren: 0.03 } },
} as const;

const optionMotion = {
  closed: { opacity: 0, x: -6 },
  open: { opacity: 1, x: 0 },
};

function TimePicker({ value, onChange }: { value: string; onChange: (value: string) => void }) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const current = DIFFICULTIES.find((option) => option.value === value) ?? DIFFICULTIES[1];
  useEffect(() => {
    if (!open) return undefined;
    const onPointer = (event: PointerEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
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
  return (
    <div className="time-picker" ref={root}>
      <button
        ref={trigger}
        type="button"
        className="secondary time-button"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={`Solo time limit: ${current.label}, ${current.seconds} seconds`}
        onClick={() => setOpen((shown) => !shown)}
      >
        <ClockIcon />
        <span className="time-value">
          <AnimatePresence mode="wait" initial={false}>
            <motion.span
              key={current.seconds}
              initial={{ y: 8, opacity: 0 }}
              animate={{ y: 0, opacity: 1 }}
              exit={{ y: -8, opacity: 0 }}
              transition={{ duration: 0.12 }}
            >
              {current.seconds}s
            </motion.span>
          </AnimatePresence>
        </span>
        <motion.svg
          viewBox="0 0 24 24"
          width="16"
          height="16"
          fill="none"
          stroke="currentColor"
          strokeWidth="2"
          strokeLinecap="round"
          strokeLinejoin="round"
          aria-hidden="true"
          animate={{ rotate: open ? 180 : 0 }}
          transition={{ duration: 0.2 }}
        >
          <path d="M6 15l6-6 6 6" />
        </motion.svg>
      </button>
      <AnimatePresence>
        {open ? (
          <motion.div
            className="time-menu"
            role="menu"
            aria-label="Solo time limit"
            variants={menuMotion}
            initial="closed"
            animate="open"
            exit="closed"
          >
            {DIFFICULTIES.map((option) => (
              <motion.button
                key={option.value}
                type="button"
                role="menuitemradio"
                aria-checked={option.value === value}
                variants={optionMotion}
                onClick={() => {
                  onChange(option.value);
                  setOpen(false);
                  trigger.current?.focus();
                }}
              >
                {option.label}
                <span className="time-option">{option.seconds}s</span>
              </motion.button>
            ))}
          </motion.div>
        ) : null}
      </AnimatePresence>
    </div>
  );
}

function ClockIcon() {
  return (
    <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <circle cx="12" cy="12" r="9" />
      <path d="M12 7v5l3 2" />
    </svg>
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
          <button type="button" className="leave-queue" onClick={onLeave} disabled={leaving}>
            <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" aria-hidden="true">
              <path d="M6 6l12 12M18 6L6 18" />
            </svg>
            Leave queue
          </button>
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
