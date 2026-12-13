import { useQueryClient } from "@tanstack/react-query";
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
  useAnswer,
  useGuest,
  useJoinQueue,
  useLeaderboard,
  useLeaveQueue,
  useLogin,
  useLogout,
  useMe,
  useOffer,
  useRegister,
  useSession,
  useSolo,
} from "./queries";
import type { Game, RoundResult, Screen } from "./types";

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
  const offer = useOffer();
  const answer = useAnswer();
  const [screen, setScreen] = useState<Screen>("lobby");
  const [game, setGame] = useState<Game | null>(null);
  const [result, setResult] = useState<RoundResult | null>(null);
  const [status, setStatus] = useState("Idle");
  const [now, setNow] = useState(Date.now());
  const [notice, setNotice] = useState("");
  const [accountOpen, setAccountOpen] = useState(false);
  const guestAttempt = useRef(false);
  const socketRef = useRef<WebSocket | null>(null);
  const sessionRef = useRef<CallSession | null>(null);
  const startCallRef = useRef<((message: Game) => Promise<void>) | null>(null);
  const board = useLeaderboard(screen === "board" && Boolean(session.data));
  const user = session.data ? { ...session.data, ...profile.data } : null;
  const access = session.data?.access_token || "";

  useEffect(() => {
    if (!access) return undefined;
    const socket = connectSocket(access, {
      onIdle: () => {
        setStatus("Idle");
        setGame(null);
        setResult(null);
        setScreen("lobby");
      },
      onQueued: () => {
        setStatus("Waiting for an opponent");
        setScreen("lobby");
      },
      onPlay: (message) => {
        setResult(null);
        setGame({ ...message, live: false });
        setStatus("Connecting");
        setScreen("play");
        void startCallRef.current?.(message);
      },
      onStarted: (message) => {
        setGame((current) => (
          current && current.game_id === message.game_id ? { ...current, ...message, live: true } : current
        ));
        setStatus("Live");
      },
      onRenegotiate: (message) => sessionRef.current?.acceptOffer(message),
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
    for (const mutation of [login, register, guest, joinQueue, leaveQueue, solo, offer, answer]) {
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
      game: message,
      onStatus: setStatus,
      onError: (err) => setNotice(err.message || "The connection failed."),
      sendOffer: (gameId, sdp) => offer.mutateAsync({ gameId, sdp }),
      sendAnswer: (gameId, sdp) => answer.mutateAsync({ gameId, sdp }),
    });
    sessionRef.current = call;
    try {
      await call.start();
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "The connection failed.");
    }
  }

  startCallRef.current = startCall;

  async function queue() {
    resetErrors();
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ video: true });
      stream.getTracks().forEach((track) => track.stop());
    } catch {
      setNotice("Allow the camera before joining the queue.");
      return;
    }
    joinQueue.mutate(undefined, { onSuccess: () => setStatus("Waiting for an opponent") });
  }

  function leave() {
    resetErrors();
    leaveQueue.mutate(undefined, { onSuccess: () => setStatus("Idle") });
  }

  function startSolo(difficulty: string) {
    resetErrors();
    solo.mutate(difficulty);
  }

  function requeue() {
    sessionRef.current?.stop();
    setResult(null);
    setGame(null);
    setScreen("lobby");
    queue();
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
  const error = notice || problem(guest, joinQueue, leaveQueue, solo, offer, answer, screen === "board" ? board : null);
  const waiting = !user && (session.isPending || guest.isPending);
  const back = () => setScreen(game ? "play" : "lobby");

  return (
    <main className="app">
      <Header
        user={user}
        onBack={screen === "board" || screen === "profile" ? back : undefined}
        onBoard={() => setScreen("board")}
        onProfile={() => setScreen("profile")}
      />
      {error ? <p className="error">{error}</p> : null}
      {waiting ? <p>Loading…</p> : null}
      {guest.isError && !user ? (
        <button type="button" onClick={() => guest.mutate()}>Play as guest</button>
      ) : null}
      {accountOpen && user?.kind !== "account" ? (
        <div className="overlay">
          <Auth login={login} register={register} onReset={resetErrors} onClose={() => setAccountOpen(false)} />
        </div>
      ) : null}
      {screen === "lobby" && user ? (
        <Lobby
          status={status}
          joining={joinQueue.isPending}
          leaving={leaveQueue.isPending}
          starting={solo.isPending}
          onQueue={queue}
          onLeave={leave}
          onSolo={startSolo}
        />
      ) : null}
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
      {screen === "play" && game ? <Play game={game} result={result} remaining={remaining} onRequeue={requeue} /> : null}
    </main>
  );
}
