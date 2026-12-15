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
const view: { local: HTMLVideoElement | null; remote: Map<string, HTMLVideoElement> } = { local: null, remote: new Map() };
// Remote camera tracks and their video elements, both keyed by participant identity (the user id).
const remoteVideos = new Map<string, RemoteTrack>();
const remoteRefs = new Map<string, (node: HTMLVideoElement | null) => void>();

export function attachLocal(node: HTMLVideoElement | null) {
  view.local = node;
  if (node && sessionHolder.current) node.srcObject = sessionHolder.current.media;
}

// Returns a stable ref callback for one participant's video element.
export function attachRemote(identity: string) {
  let ref = remoteRefs.get(identity);
  if (!ref) {
    ref = (node) => {
      if (!node) {
        view.remote.delete(identity);
        return;
      }
      view.remote.set(identity, node);
      remoteVideos.get(identity)?.attach(node);
    };
    remoteRefs.set(identity, ref);
  }
  return ref;
}

function detachRemote(identity: string) {
  const track = remoteVideos.get(identity);
  const node = view.remote.get(identity);
  if (track && node) track.detach(node);
  remoteVideos.delete(identity);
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
      room.on(RoomEvent.TrackSubscribed, (track, _publication, participant) => {
        if (session.stopping || sessionHolder.current !== session) return;
        if (track.kind === Track.Kind.Video) {
          remoteVideos.set(participant.identity, track);
          const node = view.remote.get(participant.identity);
          if (node) track.attach(node);
        } else if (track.kind === Track.Kind.Audio) {
          audio.push(track.attach());
        }
      });
      room.on(RoomEvent.TrackUnsubscribed, (track, _publication, participant) => {
        if (track.kind === Track.Kind.Video && remoteVideos.get(participant.identity) === track) {
          detachRemote(participant.identity);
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
        for (const identity of [...remoteVideos.keys()]) detachRemote(identity);
        for (const node of view.remote.values()) node.srcObject = null;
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
