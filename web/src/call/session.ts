import { DisconnectReason, LocalVideoTrack, Room, RoomEvent, Track, type RemoteTrack } from "livekit-client";
import type { TraceMessage } from "../types";
import { currentFacing, enqueueCamera, noteDevices, openVideo, otherDeviceId, rememberFacing, type Facing } from "./camera";

// The data channel topic the scanner sends frame and scan traces on.
const TRACE_TOPIC = "scan";
const SCANNER_PREFIX = "scanner-";
const decoder = new TextDecoder();

export type CallSession = {
  media: MediaStream;
  stopping: boolean;
  start: () => Promise<void>;
  stop: () => void;
  // Switches the published camera between the front and back lenses. The microphone stays up.
  flipCamera: () => Promise<void>;
  // Starts remote audio the browser refused to play. Only works when called from a click or tap.
  enableAudio: () => void;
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

function showLocal(media: MediaStream) {
  const node = view.local;
  if (!node) return;
  // Reassigning picks up a track added to a stream the element is already playing.
  node.srcObject = null;
  node.srcObject = media;
  void node.play().catch(() => undefined);
}

function mountVideo(media: MediaStream, track: MediaStreamTrack) {
  for (const existing of media.getVideoTracks()) {
    if (existing !== track) media.removeTrack(existing);
  }
  if (!media.getVideoTracks().includes(track)) media.addTrack(track);
  showLocal(media);
}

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

type EncodedReceiver = RTCRtpReceiver & {
  createEncodedStreams?: () => { readable: ReadableStream; writable: WritableStream };
};
const piped = new WeakSet<RTCRtpReceiver>();

// The frame metadata worker puts Chrome's connection in a mode where a received track stays silent
// until its encoded frames are piped through. livekit-client pipes video only, so audio is piped here.
function passThrough(track: RemoteTrack) {
  const receiver = track.receiver as EncodedReceiver | undefined;
  if (!receiver?.createEncodedStreams || piped.has(receiver)) return;
  try {
    const { readable, writable } = receiver.createEncodedStreams();
    piped.add(receiver);
    void readable.pipeTo(writable).catch(() => undefined);
  } catch {
    // The connection is not in that mode, so frames already flow.
  }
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
  onAudioBlocked,
  onTrace,
  credentials,
}: {
  media: MediaStream;
  gameId: string;
  onError: (err: Error) => void;
  onAudioBlocked: (blocked: boolean) => void;
  onTrace: (message: TraceMessage) => void;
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
  async function retarget(track: LocalVideoTrack, target: Facing, previous: MediaTrackSettings) {
    const avoid = previous.deviceId;
    let switched = false;
    try {
      await track.restartTrack({ facingMode: target });
      switched = true;
    } catch {
      switched = false;
    }
    const same = Boolean(avoid && track.mediaStreamTrack.getSettings().deviceId === avoid);
    if (switched && !same) return;
    const other = await otherDeviceId(avoid);
    if (!other) {
      if (switched) return;
      await restoreTrack(track, previous);
      throw new Error("Could not switch cameras.");
    }
    try {
      await track.restartTrack({ deviceId: other });
    } catch {
      await restoreTrack(track, previous);
      throw new Error("Could not switch cameras.");
    }
  }

  async function restoreTrack(track: LocalVideoTrack, previous: MediaTrackSettings) {
    if (previous.deviceId) {
      try {
        await track.restartTrack({ deviceId: previous.deviceId });
        return;
      } catch {
        // The exact device is gone. Try the lens it reported.
      }
    }
    const mode: Facing = previous.facingMode === "environment" ? "environment" : "user";
    await track.restartTrack({ facingMode: mode }).catch(() => undefined);
  }

  async function reopen(previous: MediaTrackSettings): Promise<MediaStreamTrack | undefined> {
    try {
      const mode: Facing = previous.facingMode === "environment" ? "environment" : "user";
      const stream = await navigator.mediaDevices.getUserMedia({
        video: previous.deviceId ? { deviceId: { exact: previous.deviceId } } : { facingMode: { ideal: mode } },
      });
      return stream.getVideoTracks()[0];
    } catch {
      return undefined;
    }
  }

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
          passThrough(track);
          audio.push(track.attach());
        }
      });
      room.on(RoomEvent.TrackUnsubscribed, (track, _publication, participant) => {
        if (track.kind === Track.Kind.Video && remoteVideos.get(participant.identity) === track) {
          detachRemote(participant.identity);
        }
      });
      // The browser can refuse to play remote audio until the page is clicked. Nothing else reports it.
      room.on(RoomEvent.AudioPlaybackStatusChanged, () => {
        if (session.stopping || sessionHolder.current !== session) return;
        onAudioBlocked(!room.canPlaybackAudio);
      });
      // Players cannot publish data, so only the hidden scanner sends on this topic.
      room.on(RoomEvent.DataReceived, (payload, participant, _kind, topic) => {
        if (session.stopping || topic !== TRACE_TOPIC) return;
        if (participant && !participant.identity.startsWith(SCANNER_PREFIX)) return;
        try {
          onTrace(JSON.parse(decoder.decode(payload)) as TraceMessage);
        } catch {
          // A malformed trace only costs one mark on the scan strip.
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
      await enqueueCamera(async () => {
        if (session.stopping) return;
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
      });
    },
    flipCamera: () => enqueueCamera(async () => {
      if (session.stopping) return;
      const current = media.getVideoTracks()[0];
      if (!current) return;
      const previous = current.getSettings();
      const reported = previous.facingMode === "user" || previous.facingMode === "environment" ? previous.facingMode : currentFacing();
      const target: Facing = reported === "environment" ? "user" : "environment";
      const published = room.localParticipant.getTrackPublication(Track.Source.Camera)?.videoTrack;
      if (published instanceof LocalVideoTrack) {
        try {
          await retarget(published, target, previous);
        } catch (error) {
          if (session.stopping) return;
          throw error;
        }
        if (session.stopping) return;
        const track = published.mediaStreamTrack;
        mountVideo(media, track);
        rememberFacing(track, target);
        noteDevices();
        return;
      }
      // The room is still connecting. Stop the open lens before asking for the other one.
      current.stop();
      try {
        const track = await openVideo(target, previous.deviceId);
        mountVideo(media, track);
        rememberFacing(track, target);
        noteDevices();
      } catch (error) {
        const restored = await reopen(previous);
        if (restored) mountVideo(media, restored);
        throw error instanceof Error ? error : new Error("Could not switch cameras.");
      }
    }),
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
        onAudioBlocked(false);
      }
      void room.disconnect();
      frameMetadataWorker.terminate();
      media.getTracks().forEach((track) => track.stop());
    },
    enableAudio: () => {
      if (session.stopping) return;
      // A refusal comes back through AudioPlaybackStatusChanged, so the button stays up.
      void room.startAudio().catch(() => undefined);
    },
  };
  sessionHolder.current = session;
  return session;
}
