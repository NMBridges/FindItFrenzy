import { useQueryClient } from "@tanstack/react-query";
import { AnimatePresence, MotionConfig, motion, type Variants } from "framer-motion";
import { useEffect, useRef, useState } from "react";
import { connectSocket } from "./call/socket";
import { createSession, type CallSession } from "./call/session";
import { Auth } from "./components/Auth";
import { Header } from "./components/Header";
import { Leaderboard } from "./components/Leaderboard";
import { Lobby } from "./components/Lobby";
import { Play } from "./components/Play";
import { Profile } from "./components/Profile";
import {
  meKey,
  sessionKey,
  useGuest,
  useJoin,
  useJoinQueue,
  useLeaderboard,
  useLeaveQueue,
  useLogin,
  useLogout,
  useMe,
  useRegister,
  useSession,
  useRematch,
  useSolo,
} from "./queries";
import type { Game, RoundResult, Screen } from "./types";

const pageMotion: Variants = {
  enter: (direction: number) => ({ opacity: 0, x: 20 * direction }),
  center: { opacity: 1, x: 0, transition: { duration: 0.22, ease: "easeOut" } },
  exit: (direction: number) => ({ opacity: 0, x: -20 * direction, transition: { duration: 0.14, ease: "easeIn" } }),
};

function problem(...sources: Array<{ isError: boolean; error: unknown } | null | undefined>) {
  for (const source of sources) {
    if (source?.isError && source.error instanceof Error) return source.error.message;
  }
  return "";
}

export default function App() {
  const queryClient = useQueryClient();
  const session = useSession();
  const profile = useMe(Boolean(session.data?.access_token));
  const login = useLogin();
  const register = useRegister();
  const guest = useGuest();
  const logoutMutation = useLogout();
  const joinQueue = useJoinQueue();
  const leaveQueue = useLeaveQueue();
  const solo = useSolo();
  const joinCall = useJoin();
  const rematch = useRematch();
  const [screen, setScreen] = useState<Screen>("lobby");
  const [game, setGame] = useState<Game | null>(null);
  const [result, setResult] = useState<RoundResult | null>(null);
  const [status, setStatus] = useState("Idle");
  const [now, setNow] = useState(Date.now());
  const [notice, setNotice] = useState("");
  const [rematchWaiting, setRematchWaiting] = useState(false);
  const [accountOpen, setAccountOpen] = useState(false);
  const guestAttempt = useRef(false);
  const socketRef = useRef<ReturnType<typeof connectSocket> | null>(null);
  const sessionRef = useRef<CallSession | null>(null);
  const startCallRef = useRef<((message: Game) => Promise<void>) | null>(null);
  const latest = useRef({ game, result, status });
  latest.current = { game, result, status };
  const board = useLeaderboard(screen === "board" && Boolean(session.data));
  const user = session.data ? { ...session.data, ...profile.data } : null;
  const access = session.data?.access_token || "";

  useEffect(() => {
    if (!access) return undefined;
    const socket = connectSocket(access, {
      onIdle: () => {
        // Opens every connection, reconnects included, when the server holds no queue entry or round for us.
        const seen = latest.current;
        if (seen.result) return;
        if (seen.game) {
          sessionRef.current?.stop();
          setNotice("You were disconnected, so the round ended.");
        } else if (seen.status === "Waiting for an opponent") {
          setNotice("You were disconnected and left the queue.");
        }
        setStatus("Idle");
        setGame(null);
        setScreen((current) => (current === "play" ? "lobby" : current));
      },
      onQueued: () => {
        setStatus("Waiting for an opponent");
        setScreen("lobby");
      },
      onPlay: (message) => {
        setRematchWaiting(false);
        setResult(null);
        setGame({ ...message, live: false });
        setStatus("Connecting");
        setScreen("play");
        void startCallRef.current?.(message);
      },
      onCountdown: (message) => {
        setGame((current) => (
          current && current.game_id === message.game_id
            ? { ...current, countdown_seconds: message.seconds, live: false }
            : current
        ));
        setStatus("Get ready");
      },
      onStarted: (message) => {
        setGame((current) => (
          current && current.game_id === message.game_id
            ? { ...current, ...message, countdown_seconds: undefined, live: true }
            : current
        ));
        setStatus("Live");
      },
      onEnded: (message) => {
        setResult(message);
        setStatus(message.you_kicked ? "Removed" : message.you_won ? "You found it" : "Round over");
        if (message.you_kicked) sessionRef.current?.stop();
      },
      onOpponentLeft: () => setStatus("Your opponent left"),
      onClosed: () => {
        sessionRef.current?.stop();
        setGame(null);
        setResult(null);
        setStatus("Idle");
        setScreen("lobby");
        void queryClient.invalidateQueries({ queryKey: meKey });
      },
      onUnauthorized: () => void queryClient.refetchQueries({ queryKey: sessionKey }),
    });
    socketRef.current = socket;
    return () => {
      socket.close();
      sessionRef.current?.stop();
    };
  }, [access, queryClient]);

  useEffect(() => {
    if (session.data) {
      guestAttempt.current = false;
      return;
    }
    if (session.isPending || guest.isPending || guestAttempt.current) return;
    if (!session.isFetched && !session.isError) return;
    guestAttempt.current = true;
    guest.mutate();
  }, [session.data, session.isPending, session.isFetched, session.isError, guest.isPending, guest.mutate]);

  useEffect(() => {
    if (user?.kind === "account") setAccountOpen(false);
  }, [user?.kind]);

  useEffect(() => {
    if (!result?.open_until) return undefined;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [result?.open_until]);

  function resetErrors() {
    setNotice("");
    for (const mutation of [login, register, guest, joinQueue, leaveQueue, solo, joinCall, rematch]) {
      mutation.reset();
    }
  }

  async function startCall(message: Game) {
    sessionRef.current?.stop();
    resetErrors();
    let media: MediaStream;
    try {
      media = await navigator.mediaDevices.getUserMedia({ video: true, audio: true });
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Could not start the camera.");
      setStatus("Camera unavailable");
      return;
    }
    const call = createSession({
      media,
      gameId: message.game_id,
      onError: (err) => setNotice(err.message || "The connection failed."),
      join: (gameId) => joinCall.mutateAsync(gameId),
    });
    sessionRef.current = call;
    try {
      await call.start();
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "The connection failed.");
    }
  }

  startCallRef.current = startCall;

  async function queue(done?: () => void) {
    resetErrors();
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ video: true });
      stream.getTracks().forEach((track) => track.stop());
    } catch {
      setNotice("Allow the camera before joining the queue.");
      done?.();
      return;
    }
    joinQueue.mutate(undefined, {
      onSuccess: () => setStatus("Waiting for an opponent"),
      onSettled: () => done?.(),
    });
  }

  function leave() {
    resetErrors();
    leaveQueue.mutate(undefined, { onSuccess: () => setStatus("Idle") });
  }

  function startSolo(difficulty: string) {
    resetErrors();
    solo.mutate(difficulty);
  }

  function leavePlay() {
    setResult(null);
    setGame(null);
    setScreen("lobby");
  }

  function voteRematch() {
    if (!game) return;
    resetErrors();
    rematch.mutate(game.game_id, { onSuccess: () => setRematchWaiting(true) });
  }

  function requeue() {
    sessionRef.current?.stop();
    // Stay on the result until the queue answers, so the lobby opens straight onto the right screen.
    void queue(leavePlay);
  }

  function menu() {
    sessionRef.current?.stop();
    setStatus("Idle");
    leavePlay();
  }

  function logout() {
    sessionRef.current?.stop();
    socketRef.current?.close();
    setGame(null);
    setResult(null);
    setStatus("Idle");
    setScreen("lobby");
    logoutMutation.mutate();
  }

  const remaining = result?.open_until ? Math.max(0, Math.ceil((Date.parse(result.open_until) - now) / 1000)) : null;
  const error = notice || problem(guest, joinQueue, leaveQueue, solo, joinCall, rematch, screen === "board" ? board : null);
  const waiting = !user && (session.isPending || guest.isPending);
  const back = () => setScreen(game ? "play" : "lobby");
  const page = screen === "board" || screen === "profile" ? screen : "main";
  const direction = page === "main" ? -1 : 1;

  return (
    <main className="app">
      <Header
        user={user}
        wordmark={screen !== "board"}
        onBack={screen === "board" || screen === "profile" ? back : undefined}
        onBoard={() => setScreen("board")}
        onProfile={() => setScreen("profile")}
      />
      {error ? <p className="error">{error}</p> : null}
      {waiting ? <p>Loading…</p> : null}
      {guest.isError && !user ? (
        <button type="button" onClick={() => guest.mutate()}>Play as guest</button>
      ) : null}
      <AnimatePresence>
        {accountOpen && user?.kind !== "account" ? (
          <Auth key="auth" login={login} register={register} onReset={resetErrors} onClose={() => setAccountOpen(false)} />
        ) : null}
      </AnimatePresence>
      <MotionConfig reducedMotion="user">
        <AnimatePresence mode="wait" initial={false} custom={direction}>
          <motion.div
            key={page}
            custom={direction}
            variants={pageMotion}
            initial="enter"
            animate="center"
            exit="exit"
          >
            <AnimatePresence mode="wait" initial={false}>
              {screen === "lobby" && user ? (
                <Lobby
                  key="lobby"
                  status={status}
                  joining={joinQueue.isPending}
                  leaving={leaveQueue.isPending}
                  starting={solo.isPending}
                  onQueue={() => void queue()}
                  onLeave={leave}
                  onSolo={startSolo}
                />
              ) : null}
              {screen === "play" && game && user ? (
                <motion.div key="play" exit={{ opacity: 0, transition: { duration: 0.28, ease: "easeIn" } }}>
                  <Play
                    game={game}
                    userId={user.user_id}
                    result={result}
                    remaining={remaining}
                    starting={solo.isPending}
                    rematchWaiting={rematchWaiting || rematch.isPending}
                    onRematch={voteRematch}
                    onRequeue={requeue}
                    onSolo={startSolo}
                    onMenu={menu}
                  />
                </motion.div>
              ) : null}
            </AnimatePresence>
            {screen === "profile" && user?.kind === "account" ? (
              <Profile
                user={user}
                loggingOut={logoutMutation.isPending}
                onLogout={logout}
              />
            ) : null}
            {screen === "board" && user ? (
              <Leaderboard
                rows={board.data?.ratings || []}
                loading={board.isPending}
                guest={user.kind !== "account"}
                onAccount={() => setAccountOpen(true)}
              />
            ) : null}
          </motion.div>
        </AnimatePresence>
      </MotionConfig>
    </main>
  );
}
