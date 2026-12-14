import { DisconnectReason, Room, RoomEvent, Track, type RemoteTrack } from "livekit-client";

export type CallSession = {
  media: MediaStream;
  stopping: boolean;
  start: () => Promise<void>;
  stop: () => void;
};

const QUIET = new Set<DisconnectReason>([
  DisconnectReason.CLIENT_INITIATED,
  DisconnectReason.ROOM_DELETED,
  DisconnectReason.PARTICIPANT_REMOVED,
  DisconnectReason.DUPLICATE_IDENTITY,
]);

const sessionHolder: { current: CallSession | null } = { current: null };
const view: { local: HTMLVideoElement | null; remote: HTMLVideoElement | null } = { local: null, remote: null };
let remoteVideo: RemoteTrack | null = null;

export function attachLocal(node: HTMLVideoElement | null) {
  view.local = node;
  if (node && sessionHolder.current) node.srcObject = sessionHolder.current.media;
}

export function attachRemote(node: HTMLVideoElement | null) {
  view.remote = node;
  if (node && remoteVideo) remoteVideo.attach(node);
}

export function createSession({
  media,
  gameId,
  onError,
  credentials,
}: {
  media: MediaStream;
  gameId: string;
  onError: (err: Error) => void;
  credentials: (gameId: string) => Promise<{ url: string; token: string }>;
}): CallSession {
  const frameMetadataWorker = new Worker(
    new URL("livekit-client/frame-metadata-worker", import.meta.url),
    { type: "module" },
  );
  const room = new Room({
    adaptiveStream: true,
    dynacast: true,
    frameMetadata: { worker: frameMetadataWorker },
  });
  const audio: HTMLMediaElement[] = [];
  const session: CallSession = {
    media,
    stopping: false,
    start: async () => {
      if (view.local) view.local.srcObject = media;
      room.on(RoomEvent.TrackSubscribed, (track) => {
        if (session.stopping || sessionHolder.current !== session) return;
        if (track.kind === Track.Kind.Video) {
          remoteVideo = track;
          if (view.remote) track.attach(view.remote);
        } else if (track.kind === Track.Kind.Audio) {
          audio.push(track.attach());
        }
      });
      room.on(RoomEvent.Disconnected, (reason) => {
        if (session.stopping || (reason && QUIET.has(reason))) return;
        onError(new Error("The connection failed."));
      });
      const creds = await credentials(gameId);
      if (session.stopping) return;
      await room.connect(creds.url, creds.token);
      if (session.stopping) {
        await room.disconnect();
        return;
      }
      const video = media.getVideoTracks()[0];
      const mic = media.getAudioTracks()[0];
      if (video) {
        await room.localParticipant.publishTrack(video, {
          source: Track.Source.Camera,
          simulcast: true,
          frameMetadata: { timestamp: true },
        });
      }
      if (mic) {
        await room.localParticipant.publishTrack(mic, { source: Track.Source.Microphone });
      }
    },
    stop: () => {
      if (session.stopping) return;
      session.stopping = true;
      for (const element of audio) {
        element.pause();
        element.srcObject = null;
        element.remove();
      }
      if (sessionHolder.current === session) {
        remoteVideo = null;
        if (view.remote) view.remote.srcObject = null;
        sessionHolder.current = null;
      }
      void room.disconnect();
      frameMetadataWorker.terminate();
      media.getTracks().forEach((track) => track.stop());
    },
  };
  sessionHolder.current = session;
  return session;
}
