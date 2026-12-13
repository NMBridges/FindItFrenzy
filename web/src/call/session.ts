import type { Game, Renegotiate, Sdp } from "../types";
import { waitForIce } from "./ice";

export type CallSession = {
  media: MediaStream;
  pc: RTCPeerConnection | null;
  stopping: boolean;
  remoteStream: MediaStream | null;
  chain: Promise<void>;
  start: () => Promise<void>;
  acceptOffer: (message: Renegotiate) => void;
  stop: () => void;
};

function description(type: string | undefined, sdp: string): RTCSessionDescriptionInit {
  const kind = type === "offer" || type === "answer" || type === "pranswer" || type === "rollback" ? type : "answer";
  return { type: kind, sdp };
}

const sessionHolder: { current: CallSession | null } = { current: null };
const view: { local: HTMLVideoElement | null; remote: HTMLVideoElement | null } = { local: null, remote: null };

export function attachLocal(node: HTMLVideoElement | null) {
  view.local = node;
  if (node && sessionHolder.current) node.srcObject = sessionHolder.current.media;
}

export function attachRemote(node: HTMLVideoElement | null) {
  view.remote = node;
  if (node && sessionHolder.current?.remoteStream) node.srcObject = sessionHolder.current.remoteStream;
}

export function createSession({
  media,
  game,
  onStatus,
  onError,
  sendOffer,
  sendAnswer,
}: {
  media: MediaStream;
  game: Game;
  onStatus: (status: string) => void;
  onError: (err: Error) => void;
  sendOffer: (gameId: string, sdp: Sdp) => Promise<Sdp>;
  sendAnswer: (gameId: string, sdp: Sdp) => Promise<unknown>;
}): CallSession {
  const session: CallSession = {
    media,
    pc: null,
    stopping: false,
    remoteStream: null,
    chain: Promise.resolve(),
    start: async () => {
      if (view.local) view.local.srcObject = media;
      const pc = new RTCPeerConnection({ iceServers: game.ice_servers || [] });
      session.pc = pc;
      for (const track of media.getTracks()) pc.addTrack(track, media);
      pc.addEventListener("track", (event) => {
        const [stream] = event.streams;
        session.remoteStream = stream;
        if (view.remote) view.remote.srcObject = stream;
      });
      pc.addEventListener("connectionstatechange", () => {
        if (session.stopping) return;
        if (pc.connectionState === "connected") onStatus("Live");
        if (pc.connectionState === "failed") onError(new Error("The connection failed."));
      });
      const offer = await pc.createOffer();
      await pc.setLocalDescription(offer);
      await waitForIce(pc);
      const remote = await sendOffer(game.game_id, {
        sdp: pc.localDescription?.sdp || "",
        type: pc.localDescription?.type || offer.type,
      });
      if (session.stopping || !pc.localDescription) return;
      await pc.setRemoteDescription(description(remote.type, remote.sdp));
    },
    acceptOffer: (message) => {
      session.chain = session.chain.then(async () => {
        if (!session.pc || session.stopping) return;
        await session.pc.setRemoteDescription(description(message.sdp_type || "offer", message.sdp));
        const reply = await session.pc.createAnswer();
        await session.pc.setLocalDescription(reply);
        await waitForIce(session.pc);
        if (!session.pc.localDescription) return;
        await sendAnswer(game.game_id, {
          sdp: session.pc.localDescription.sdp,
          type: session.pc.localDescription.type,
        });
      }).catch((err: unknown) => {
        onError(err instanceof Error ? err : new Error("The connection failed."));
      });
    },
    stop: () => {
      if (session.stopping) return;
      session.stopping = true;
      session.pc?.close();
      media.getTracks().forEach((track) => track.stop());
      if (sessionHolder.current === session) sessionHolder.current = null;
    },
  };
  sessionHolder.current = session;
  return session;
}
