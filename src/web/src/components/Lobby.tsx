import { AnimatePresence, MotionConfig, PresenceContext, motion, type Variants } from "framer-motion";
import { useContext, useEffect, useRef, useState } from "react";
import { claimPreview, currentFacing, enqueueCamera, noteDevices, previewTicket, releasePreview, rememberFacing, toggleFacing, useCameras, videoConstraints } from "../call/camera";
import { FlipCamera } from "./FlipCamera";
import { TimePicker } from "./TimePicker";

type LobbyProps = {
  status: string;
  joining: boolean;
  leaving: boolean;
  starting: boolean;
  onQueue: () => void;
  onLeave: () => void;
  onSolo: (difficulty: string) => void;
};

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
  const soloQueued = status === "Queued for a solo game";
  // The parent blocks entrance animations only when the lobby arrives as part of a page slide.
  const intro = useContext(PresenceContext)?.initial !== false;
  return (
    <MotionConfig reducedMotion="user">
      <AnimatePresence mode="wait" initial={intro}>
        {queued || soloQueued ? (
          <Queue key={soloQueued ? "solo-queue" : "queue"} solo={soloQueued} leaving={leaving} onLeave={onLeave} />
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
            You and an opponent are asked to find the same object.
            <br></br>
            First to show it to the camera wins.
          </p>
        </motion.div>
        <motion.button type="button" className="play" variants={rise} onClick={onQueue} disabled={joining}>
          Find an opponent
        </motion.button>
        <motion.p className="divider" variants={rise}>or play solo against the clock</motion.p>
        <motion.div className="solo-row" variants={rise}>
          <button type="button" className="yellow" disabled={starting} onClick={() => onSolo(difficulty)}>
            {starting ? "Queued" : "Start solo"}
          </button>
          <TimePicker value={difficulty} onChange={setDifficulty} />
        </motion.div>
      </div>
    </motion.section>
  );
}

type QueueProps = Pick<LobbyProps, "leaving" | "onLeave"> & { solo?: boolean };

function Queue({ leaving, onLeave, solo = false }: QueueProps) {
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
            <p className="target" role="status">{solo ? "You’re queued" : "Finding an opponent"}<Dots /></p>
            <p className="queue-elapsed muted">{Math.floor(seconds / 60)}:{String(seconds % 60).padStart(2, "0")}</p>
          </div>
          {solo ? null : (
            <button type="button" className="leave-queue" onClick={onLeave} disabled={leaving}>
              <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" aria-hidden="true">
                <path d="M6 6l12 12M18 6L6 18" />
              </svg>
              Leave queue
            </button>
          )}
        </div>
        <div className={solo ? "videos solo" : "videos"}>
          <div className="video-card self">
            <CameraPreview />
            <FlipCamera onFlip={toggleFacing} />
            <span>You</span>
          </div>
          {solo ? null : (
            <div className="peers">
              <div className="video-card">
                <Radar />
                <span>Opponent</span>
              </div>
            </div>
          )}
        </div>
      </div>
      <aside className="stage-bar">
        <p className="muted">
          {solo
            ? "Your game is starting. The clock begins once you’re in."
            : "You’ll both be asked to find the same object. First to show it to the camera wins."}
        </p>
      </aside>
    </motion.section>
  );
}

function CameraPreview() {
  const video = useRef<HTMLVideoElement>(null);
  const { mirror, request } = useCameras();
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!navigator.mediaDevices) {
      setFailed(true);
      return undefined;
    }
    const ticket = previewTicket();
    let cancelled = false;
    setFailed(false);
    void enqueueCamera(async () => {
      if (cancelled || ticket !== previewTicket()) return;
      const requested = currentFacing();
      try {
        const stream = await navigator.mediaDevices.getUserMedia({ video: videoConstraints(requested) });
        if (cancelled || ticket !== previewTicket()) {
          stream.getTracks().forEach((track) => track.stop());
          return;
        }
        if (!claimPreview(stream, ticket)) return;
        const track = stream.getVideoTracks()[0];
        if (track) rememberFacing(track, requested);
        if (video.current) video.current.srcObject = stream;
        noteDevices();
      } catch {
        if (!cancelled && ticket === previewTicket()) setFailed(true);
      }
    });
    return () => {
      cancelled = true;
      releasePreview();
    };
  }, [request]);
  return (
    <>
      <video ref={video} className={mirror ? "mirror" : undefined} autoPlay playsInline muted />
      {failed ? <p className="card-note muted">Camera preview unavailable</p> : null}
    </>
  );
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
