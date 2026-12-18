import { useQueryClient } from "@tanstack/react-query";
import { AnimatePresence, MotionConfig, motion, type Variants } from "framer-motion";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { enqueueCamera, noteDevices, openCall, videoConstraints } from "./call/camera";
import { connectLobbySocket, connectSocket } from "./call/socket";
import { createSession, type CallSession } from "./call/session";
import { Auth } from "./components/Auth";
import { Header } from "./components/Header";
import { Leaderboard } from "./components/Leaderboard";
import { Legal, type LegalPage } from "./components/Legal";
import { Lobbies } from "./components/Lobbies";
import { Lobby } from "./components/Lobby";
import { Play } from "./components/Play";
import { Profile } from "./components/Profile";
import { api } from "./api";
import { haptic } from "./haptics";
import {
  meKey,
  sessionKey,
  useGuest,
  useCredentials,
  useJoinQueue,
  useLeaveQueue,
  useLogin,
  useLogout,
  useMe,
  useRegister,
  useSession,
  useSolo,
} from "./queries";
import type { Game, LobbySummary, RoundResult, ScanFrame, ScanMark, Screen, TraceMessage } from "./types";

const pageMotion: Variants = {
  enter: (direction: number) => ({ opacity: 0, x: 20 * direction }),
  center: { opacity: 1, x: 0, transition: { duration: 0.22, ease: "easeOut" } },
  exit: (direction: number) => ({ opacity: 0, x: -20 * direction, transition: { duration: 0.14, ease: "easeIn" } }),
};

const LEGAL_PATHS: Record<string, Screen> = { "/privacy": "privacy", "/terms": "terms" };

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
  const credentials = useCredentials();
  const [screen, setScreen] = useState<Screen>(() => LEGAL_PATHS[window.location.pathname] ?? "lobby");
  const legalFrom = useRef<Screen>("lobby");
  const [game, setGame] = useState<Game | null>(null);
  const [result, setResult] = useState<RoundResult | null>(null);
  const [status, setStatus] = useState("Idle");
  const [now, setNow] = useState(Date.now());
  const [notice, setNotice] = useState("");
  const [rematchWaiting, setRematchWaiting] = useState(false);
  const [warming, setWarming] = useState(false);
  const [audioBlocked, setAudioBlocked] = useState(false);
  const [rematchVoters, setRematchVoters] = useState<string[]>([]);
  const [leftIds, setLeftIds] = useState<string[]>([]);
  const [startingAgain, setStartingAgain] = useState(false);
  const [accountOpen, setAccountOpen] = useState(false);
  const [lobbiesOpen, setLobbiesOpen] = useState(false);
  // A lobby link opens with ?lobby_id=..., and it stays in the address bar while you are in that lobby.
  const pendingLobby = useRef<string | null>(new URLSearchParams(window.location.search).get("lobby_id"));
  const [sharedLobby, setSharedLobby] = useState<string | null>(pendingLobby.current);
  const connectRef = useRef<((lobbyId: string, solo: boolean) => Promise<void>) | null>(null);
  const [removed, setRemoved] = useState(false);
  const [trace, setTrace] = useState<ScanFrame[]>([]);
  const guestAttempt = useRef(false);
  const [socketEpoch, setSocketEpoch] = useState(0);
  const socketRef = useRef<ReturnType<typeof connectSocket> | null>(null);
  const lobbySocketRef = useRef<ReturnType<typeof connectLobbySocket> | null>(null);
  const sessionRef = useRef<CallSession | null>(null);
  const startCallRef = useRef<((message: Game) => Promise<void>) | null>(null);
  const joiningId = useRef<string | null>(null);
  const latest = useRef({ game, result, status });
  const roundId = useRef("");
  latest.current = { game, result, status };
  const user = session.data ? { ...session.data, ...profile.data } : null;
  const access = session.data?.access_token || "";
  const userId = session.data?.user_id || "";
  const accessRef = useRef(access);
  accessRef.current = access;

  useEffect(() => {
    // iOS still pinches when the viewport meta asks it not to. These events are how Safari zooms.
    const blockZoom = (event: Event) => event.preventDefault();
    const blockPinch = (event: TouchEvent) => {
      if (event.touches.length > 1) event.preventDefault();
    };
    document.addEventListener("gesturestart", blockZoom, { passive: false });
    document.addEventListener("gesturechange", blockZoom, { passive: false });
    document.addEventListener("touchmove", blockPinch, { passive: false });
    return () => {
      document.removeEventListener("gesturestart", blockZoom);
      document.removeEventListener("gesturechange", blockZoom);
      document.removeEventListener("touchmove", blockPinch);
    };
  }, []);

  useLayoutEffect(() => {
    const edge = screen === "lobby" || screen === "play" || screen === "board" || screen === "profile";
    document.documentElement.classList.toggle("edge", edge);
    if (!edge) {
      window.scrollTo(0, 0);
      return undefined;
    }
    // Park the window on the artwork behind the phone bars. The content scroller
    // keeps the native snap-back; the window itself must not move.
    const park = () => {
      const top = Number.parseFloat(getComputedStyle(document.body).paddingTop) || 0;
      if (Math.abs(window.scrollY - top) > 1) window.scrollTo(0, top);
    };
    // The keyboard pans this window to reveal the focused field, which drags the
    // parked padding into view. Snap back, and pin dialogs to the visible area.
    const fitViewport = (reveal: boolean) => {
      const vv = window.visualViewport;
      const root = document.documentElement;
      if (vv) {
        const covered = window.innerHeight - vv.height - vv.offsetTop;
        const keyboard = covered > 80;
        root.style.setProperty("--vv-top", keyboard ? `${Math.max(0, vv.offsetTop)}px` : "0px");
        root.style.setProperty("--vv-bottom", keyboard ? `${covered}px` : "0px");
      }
      park();
      if (!reveal) return;
      const field = document.activeElement;
      if (!(field instanceof HTMLElement)) return;
      const scroller = field.closest(".overlay");
      if (!(scroller instanceof HTMLElement)) return;
      const box = (field.closest(".field") ?? field).getBoundingClientRect();
      const frame = scroller.getBoundingClientRect();
      const pad = 16;
      if (box.bottom > frame.bottom - pad) scroller.scrollTop += box.bottom - (frame.bottom - pad);
      else if (box.top < frame.top + pad) scroller.scrollTop -= frame.top + pad - box.top;
    };
    const inPage = (target: EventTarget | null) => {
      let node = target instanceof Element ? target : null;
      while (node && node !== document.body) {
        if (node.classList.contains("app") || node.classList.contains("overlay")) return true;
        node = node.parentElement;
      }
      return false;
    };
    const onTouchMove = (event: TouchEvent) => {
      if (!inPage(event.target)) event.preventDefault();
    };
    const onWheel = (event: WheelEvent) => {
      if (!inPage(event.target)) event.preventDefault();
    };
    const onScroll = () => park();
    const onViewportScroll = () => fitViewport(false);
    const onViewportResize = () => fitViewport(true);
    fitViewport(false);
    window.addEventListener("scroll", onScroll);
    window.addEventListener("resize", onViewportResize);
    window.visualViewport?.addEventListener("scroll", onViewportScroll);
    window.visualViewport?.addEventListener("resize", onViewportResize);
    document.addEventListener("touchmove", onTouchMove, { passive: false });
    document.addEventListener("wheel", onWheel, { passive: false });
    return () => {
      document.documentElement.style.removeProperty("--vv-top");
      document.documentElement.style.removeProperty("--vv-bottom");
      window.removeEventListener("scroll", onScroll);
      window.removeEventListener("resize", onViewportResize);
      window.visualViewport?.removeEventListener("scroll", onViewportScroll);
      window.visualViewport?.removeEventListener("resize", onViewportResize);
      document.removeEventListener("touchmove", onTouchMove);
      document.removeEventListener("wheel", onWheel);
    };
  }, [screen]);

  useEffect(() => {
    const currentAccess = accessRef.current;
    if (!currentAccess) return undefined;

    function resultFor(message: RoundResult): RoundResult {
      return {
        ...message,
        you_won: Boolean(message.you_won || (message.winner_id && message.winner_id === userId)),
        you_kicked: Boolean(message.you_kicked || (message.kicked_user_id && message.kicked_user_id === userId)),
        rating_before: message.rating_before ?? null,
        rating_after: message.rating_after ?? null,
      };
    }

    function closeLobby() {
      lobbySocketRef.current?.close();
      lobbySocketRef.current = null;
    }

    function forgetLobby() {
      pendingLobby.current = null;
      setSharedLobby(null);
      const url = new URL(window.location.href);
      if (!url.searchParams.has("lobby_id")) return;
      url.searchParams.delete("lobby_id");
      window.history.replaceState(window.history.state, "", url);
    }

    function leaveLobby() {
      setWarming(false);
      closeLobby();
      sessionRef.current?.stop();
      setStartingAgain(false);
      setRematchWaiting(false);
      setRematchVoters([]);
      setLeftIds([]);
      setGame(null);
      setResult(null);
      setStatus("Idle");
      setScreen("lobby");
      void queryClient.invalidateQueries({ queryKey: meKey });
    }

    function openLobby(lobbyId: string, gatewayUrl: string) {
      closeLobby();
      lobbySocketRef.current = connectLobbySocket(accessRef.current, lobbyId, gatewayUrl, {
        onRound: (message) => {
          if (message.round_id && message.round_id !== roundId.current) {
            roundId.current = message.round_id;
            setTrace([]);
          }
          const connected = sessionRef.current && !sessionRef.current.stopping;
          const same = joiningId.current === message.game_id || (connected && latest.current.game?.game_id === message.game_id);
          setStartingAgain(false);
          setRematchWaiting(false);
          setRematchVoters([]);
          setLeftIds([]);
          setResult(null);
          setGame({ ...message, live: false });
          setWarming(false);
          setStatus(same ? "Get ready" : "Connecting");
          setScreen("play");
          if (!same) void startCallRef.current?.(message);
        },
        onWarming: () => setWarming(true),
        onCountdown: (message) => {
          setWarming(false);
          setGame((current) => (
            current && current.game_id === message.game_id
              ? { ...current, starts_at: message.starts_at, live: false }
              : current
          ));
          setStatus("Get ready");
        },
        onStarted: (message) => {
          setWarming(false);
          setGame((current) => (
            current && current.game_id === message.game_id
              ? { ...current, ...message, starts_at: undefined, live: true }
              : current
          ));
          setStatus("Live");
        },
        onEnded: (message) => {
          void queryClient.invalidateQueries({ queryKey: meKey });
          const result = resultFor(message);
          haptic(result.you_kicked ? "error" : result.you_won ? "success" : "warning");
          if (result.you_kicked) {
            setWarming(false);
            sessionRef.current?.stop();
            closeLobby();
            joiningId.current = null;
            setStartingAgain(false);
            setRematchWaiting(false);
            setRematchVoters([]);
            setLeftIds([]);
            setGame(null);
            setResult(null);
            setStatus("Idle");
            setScreen("lobby");
            setRemoved(true);
            return;
          }
          setResult(result);
          setWarming(false);
          setStartingAgain(false);
          setRematchWaiting(false);
          setRematchVoters([]);
          setStatus(result.you_won ? "You found it" : "Round over");
        },
        onVictory: (message) => {
          setResult((current) => (
            current && current.round_id === message.round_id
              ? { ...current, frame_url: message.frame_url, outline_url: message.outline_url }
              : current
          ));
        },
        onRatings: (message) => {
          void queryClient.invalidateQueries({ queryKey: meKey });
          const rating = message.ratings[userId];
          if (!rating) return;
          setResult((current) => (
            current && current.round_id === message.round_id
              ? { ...current, rating_before: rating.before, rating_after: rating.after }
              : current
          ));
        },
        onOpponentLeft: (left) => {
          if (!left || left === userId) return;
          setLeftIds((current) => current.includes(left) ? current : [...current, left]);
          setStatus("Your opponent left");
        },
        onParticipants: (gameId, participants) => {
          // Someone joined the call, possibly mid-round or after having left.
          setGame((current) => (current && current.game_id === gameId ? { ...current, participants } : current));
          setLeftIds((current) => {
            const next = current.filter((id) => !participants.some((person) => person.user_id === id));
            return next.length === current.length ? current : next;
          });
        },
        onRematch: (message) => {
          setRematchVoters(message.voters);
          setRematchWaiting(message.voters.includes(userId));
        },
        onClosed: () => leaveLobby(),
        onMissing: () => {
          // The cell no longer has this lobby. Forget the link and the replayed match,
          // or the next refresh opens it again.
          latest.current = { ...latest.current, game: null, status: "Idle" };
          forgetLobby();
          leaveLobby();
          void api.leaveQueue().catch(() => undefined);
        },
        onError: (detail) => {
          setStartingAgain(false);
          setRematchWaiting(false);
          setRematchVoters([]);
          setNotice(detail);
        },
        onUnauthorized: () => {
          void queryClient.refetchQueries({ queryKey: sessionKey }).then(() => {
            setSocketEpoch((current) => current + 1);
          });
        },
      }, async () => {
        try {
          return (await api.credentials(lobbyId)).gateway_url || "";
        } catch (err) {
          if (err instanceof Error && err.message === "Lobby not found.") return null;
          throw err;
        }
      });
    }

    connectRef.current = async (lobbyId, solo) => {
      // Asking for credentials is also what adds you to an open lobby, and the lobby socket
      // refuses non-members, so this has to finish before the socket opens. It also names the lobby's cell.
      let gatewayUrl = "";
      try {
        gatewayUrl = (await api.credentials(lobbyId)).gateway_url || "";
      } catch (err) {
        setNotice(err instanceof Error ? err.message : "Could not open that lobby.");
        forgetLobby();
        return;
      }
      roundId.current = "";
      setTrace([]);
      setNotice("");
      setStartingAgain(false);
      setRematchWaiting(false);
      setRematchVoters([]);
      setLeftIds([]);
      setWarming(false);
      setResult(null);
      setGame({ game_id: lobbyId, target: "", solo, live: false });
      setStatus("Connecting");
      setScreen("play");
      openLobby(lobbyId, gatewayUrl);
      void startCallRef.current?.({ game_id: lobbyId, target: "", solo });
    };

    const socket = connectSocket(currentAccess, {
      onIdle: () => {
        const seen = latest.current;
        if (seen.result) return;
        if (seen.game) {
          sessionRef.current?.stop();
          setNotice("You were disconnected, so the round ended.");
          void queryClient.invalidateQueries({ queryKey: meKey });
        } else if (seen.status === "Waiting for an opponent" || seen.status === "Queued for a solo game") {
          setNotice("You were disconnected and left the queue.");
        }
        closeLobby();
        setStatus("Idle");
        setGame(null);
        setScreen((current) => (current === "play" ? "lobby" : current));
      },
      onQueued: () => {
        setStatus("Waiting for an opponent");
        setScreen("lobby");
      },
      onReady: (message) => {
        setResult(null);
        setGame({ game_id: message.game_id, target: "", solo: message.solo, live: false });
        setStatus("Connecting");
        setScreen("play");
        openLobby(message.game_id, message.gateway_url || "");
        void startCallRef.current?.({ game_id: message.game_id, target: "", solo: message.solo });
      },
      onError: (detail) => setNotice(detail),
      onUnauthorized: () => {
        void queryClient.refetchQueries({ queryKey: sessionKey }).then(() => {
          setSocketEpoch((current) => current + 1);
        });
      },
    });
    socketRef.current = socket;
    return () => {
      connectRef.current = null;
      socket.close();
      closeLobby();
      sessionRef.current?.stop();
    };
    // access is read from accessRef so a new token for this same user does not drop the match.
  }, [queryClient, socketEpoch, userId]);

  useEffect(() => {
    const url = new URL(window.location.href);
    if (sharedLobby) url.searchParams.set("lobby_id", sharedLobby);
    else url.searchParams.delete("lobby_id");
    if (url.href !== window.location.href) window.history.replaceState(window.history.state, "", url);
  }, [sharedLobby]);

  useEffect(() => {
    const url = new URL(window.location.href);
    url.pathname = screen === "privacy" || screen === "terms" ? `/${screen}` : "/";
    if (url.href !== window.location.href) window.history.replaceState(window.history.state, "", url);
  }, [screen]);

  useEffect(() => {
    if (!game && !pendingLobby.current) setSharedLobby(null);
  }, [game]);

  // Follows a lobby link as soon as there is a session, guest or account.
  useEffect(() => {
    const lobbyId = pendingLobby.current;
    if (!lobbyId || !userId) return;
    pendingLobby.current = null;
    void connectRef.current?.(lobbyId, false);
  }, [userId, socketEpoch]);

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
    else setLobbiesOpen(false);
  }, [user?.kind]);

  useEffect(() => {
    if (!result?.open_until) return undefined;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [result?.open_until]);

  function connectLobby(lobby: LobbySummary) {
    pendingLobby.current = null;
    setLobbiesOpen(false);
    // Only an open lobby can be joined from its link, so only those keep it in the address bar.
    setSharedLobby(lobby.kind === "open" ? lobby.lobby_id : null);
    void connectRef.current?.(lobby.lobby_id, lobby.kind === "solo");
  }

  function resetErrors() {
    setNotice("");
    for (const mutation of [login, register, guest, joinQueue, leaveQueue, solo, credentials]) {
      mutation.reset();
    }
  }

  function noteTrace(message: TraceMessage) {
    if (!message.round_id || message.round_id !== roundId.current) return;
    if (message.type === "frame") {
      setTrace((current) => {
        if (current.some((frame) => frame.ts === message.ts)) return current;
        return [...current, { ts: message.ts, object: "pending", nsfw: "pending" }];
      });
      return;
    }
    if (message.channel !== "object" && message.channel !== "nsfw") return;
    const mark: ScanMark = message.hit ? "hit" : "miss";
    const channel = message.channel;
    setTrace((current) => {
      const found = current.some((frame) => frame.ts === message.ts);
      if (!found) {
        return [...current, {
          ts: message.ts,
          object: channel === "object" ? mark : "pending",
          nsfw: channel === "nsfw" ? mark : "pending",
        }];
      }
      return current.map((frame) => (frame.ts === message.ts ? { ...frame, [channel]: mark } : frame));
    });
  }

  async function startCall(message: Game) {
    joiningId.current = message.game_id;
    sessionRef.current?.stop();
    resetErrors();
    let media: MediaStream;
    try {
      media = await enqueueCamera(openCall);
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Could not start the camera.");
      setStatus("Camera unavailable");
      return;
    }
    const call = createSession({
      media,
      gameId: message.game_id,
      onError: (err) => setNotice(err.message || "The connection failed."),
      onAudioBlocked: setAudioBlocked,
      onTrace: noteTrace,
      credentials: (gameId) => credentials.mutateAsync(gameId),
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
    const before = joiningId.current;
    // Pairing can answer on the matchmaking socket before this request returns, and that new game wins.
    const unmatched = () => joiningId.current === before;
    try {
      await enqueueCamera(async () => {
        const stream = await navigator.mediaDevices.getUserMedia({ video: videoConstraints() });
        stream.getTracks().forEach((track) => track.stop());
        noteDevices();
      });
    } catch {
      setNotice("Allow the camera before joining the queue.");
      done?.();
      return;
    }
    joinQueue.mutate(undefined, {
      onSuccess: () => {
        if (unmatched()) setStatus("Waiting for an opponent");
      },
      onSettled: () => {
        if (unmatched()) done?.();
      },
    });
  }

  function leave() {
    resetErrors();
    leaveQueue.mutate(undefined, { onSuccess: () => setStatus("Idle") });
  }

  function startSolo(difficulty: string) {
    resetErrors();
    // The lobby is created after this request returns, so stay on the queue until the game is ready.
    setStatus("Queued for a solo game");
    solo.mutate(difficulty, {
      onError: () => setStatus((current) => (current === "Queued for a solo game" ? "Idle" : current)),
    });
  }

  function playAgain(difficulty: string) {
    if (!game) return;
    resetErrors();
    setStartingAgain(true);
    const sent = lobbySocketRef.current?.send({ type: "rematch", game_id: game.game_id, difficulty });
    if (!sent) {
      setStartingAgain(false);
      setNotice("The connection dropped. Try again.");
    }
  }

  function leavePlay() {
    setResult(null);
    setGame(null);
    setScreen("lobby");
  }

  function voteRematch() {
    if (!game) return;
    resetErrors();
    const sent = lobbySocketRef.current?.send({ type: "rematch", game_id: game.game_id });
    if (!sent) {
      setNotice("The connection dropped. Try again.");
      return;
    }
    setRematchWaiting(true);
  }

  // Closes the lobby socket first, so the lobby closing behind us cannot reset the screen.
  function leaveLobby() {
    joiningId.current = null;
    lobbySocketRef.current?.close();
    lobbySocketRef.current = null;
    sessionRef.current?.stop();
    setStartingAgain(false);
    setRematchWaiting(false);
    setRematchVoters([]);
    setLeftIds([]);
  }

  function requeue() {
    leaveLobby();
    // Stay on the result until the queue answers, so the lobby opens straight onto the right screen.
    void queue(leavePlay);
  }

  function pruneTrace(cutoff: number) {
    setTrace((current) => {
      const next = current.filter((frame) => frame.ts >= cutoff);
      return next.length === current.length ? current : next;
    });
  }

  function menu() {
    leaveLobby();
    setStatus("Idle");
    leavePlay();
  }

  // The wordmark leads home. Mid-game that is the same as Return to menu.
  function home() {
    if (game) menu();
    else setScreen("lobby");
  }

  function openLegal(page: LegalPage) {
    legalFrom.current = screen;
    setAccountOpen(false);
    setScreen(page);
  }

  function logout() {
    sessionRef.current?.stop();
    socketRef.current?.close();
    lobbySocketRef.current?.close();
    setGame(null);
    setResult(null);
    setStatus("Idle");
    setScreen("lobby");
    logoutMutation.mutate();
  }

  const remaining = result?.open_until ? Math.max(0, Math.ceil((Date.parse(result.open_until) - now) / 1000)) : null;
  const error = notice || problem(guest, joinQueue, leaveQueue, solo, credentials);
  const waiting = !user && (session.isPending || guest.isPending);
  const back = () => {
    const legal = screen === "privacy" || screen === "terms";
    setScreen(legal && legalFrom.current === "profile" ? "profile" : game ? "play" : "lobby");
  };
  const subpage = screen === "board" || screen === "profile" || screen === "privacy" || screen === "terms";
  const page = subpage ? screen : "main";
  const direction = page === "main" ? -1 : 1;

  return (
    <main className="app">
      <div className="app-inner">
      <Header
        user={user}
        wordmark={page === "main"}
        onBack={subpage ? back : undefined}
        onHome={home}
        onBoard={() => setScreen("board")}
        onProfile={() => setScreen("profile")}
        onAccount={() => setAccountOpen(true)}
        onLobbies={() => setLobbiesOpen(true)}
      />
      {error ? <p className="error">{error}</p> : null}
      {waiting ? <p>Loading…</p> : null}
      {guest.isError && !user ? (
        <button type="button" onClick={() => guest.mutate()}>Play as guest</button>
      ) : null}
      <AnimatePresence>
        {removed ? (
          <motion.div
            key="removed"
            className="overlay"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.18, ease: "easeOut" }}
          >
            <motion.div
              className="removed"
              role="dialog"
              aria-modal="true"
              aria-labelledby="removed-title"
              initial={{ opacity: 0, y: 14 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: 8 }}
              transition={{ duration: 0.22, ease: "easeOut" }}
            >
              <h2 id="removed-title">You were removed for NSFW content.</h2>
              <button type="button" onClick={() => setRemoved(false)}>Close</button>
            </motion.div>
          </motion.div>
        ) : null}
      </AnimatePresence>
      <AnimatePresence>
        {accountOpen && user?.kind !== "account" ? (
          <Auth
            key="auth"
            login={login}
            register={register}
            onReset={resetErrors}
            onClose={() => setAccountOpen(false)}
            onLegal={openLegal}
          />
        ) : null}
      </AnimatePresence>
      <AnimatePresence>
        {lobbiesOpen && user?.kind === "account" ? (
          <Lobbies key="lobbies" onConnect={connectLobby} onClose={() => setLobbiesOpen(false)} />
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
                    starting={startingAgain}
                    rematchWaiting={rematchWaiting}
                    rematchVoters={rematchVoters}
                    leftIds={leftIds}
                    warming={warming}
                    audioBlocked={audioBlocked}
                    onEnableAudio={() => sessionRef.current?.enableAudio()}
                    onFlipCamera={async () => {
                      const call = sessionRef.current;
                      if (!call || call.stopping) return;
                      try {
                        await call.flipCamera();
                      } catch (err) {
                        setNotice(err instanceof Error ? err.message : "Could not switch cameras.");
                      }
                    }}
                    trace={trace}
                    onPruneTrace={pruneTrace}
                    onRematch={voteRematch}
                    onRequeue={requeue}
                    onAgain={playAgain}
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
                onLegal={openLegal}
              />
            ) : null}
            {screen === "board" && user ? (
              <Leaderboard
                guest={user.kind !== "account"}
                onAccount={() => setAccountOpen(true)}
              />
            ) : null}
            {screen === "privacy" || screen === "terms" ? <Legal page={screen} /> : null}
          </motion.div>
        </AnimatePresence>
      </MotionConfig>
      </div>
    </main>
  );
}
