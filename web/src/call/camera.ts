import { useEffect, useState } from "react";

export type Facing = "user" | "environment";

// Phones can only have one camera open. Lobby preview, the queue check, and the live call share this queue.
let chain: Promise<void> = Promise.resolve();
let facing: Facing = "user";
let requestId = 0;
let era = 0;
let preview: MediaStream | null = null;
const listeners = new Set<() => void>();

function emit() {
  for (const listener of [...listeners]) listener();
}

export function currentFacing(): Facing {
  return facing;
}

export function cameraRequest(): number {
  return requestId;
}

export function setFacing(next: Facing) {
  if (next === facing) return;
  facing = next;
  requestId += 1;
  emit();
}

export function toggleFacing() {
  setFacing(facing === "user" ? "environment" : "user");
}

// Records which lens actually opened without asking the preview to reopen.
export function rememberFacing(track: MediaStreamTrack, requested: Facing) {
  const mode = track.getSettings().facingMode;
  const actual: Facing = mode === "user" || mode === "environment" ? mode : requested;
  if (actual === facing) return;
  facing = actual;
  emit();
}

export function subscribeCamera(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function noteDevices() {
  emit();
}

export function videoConstraints(mode: Facing = facing): MediaTrackConstraints {
  return { facingMode: { ideal: mode } };
}

export function previewTicket(): number {
  return era;
}

// Drops the lobby preview so another open can take the camera. In-flight previews notice the new era.
export function releasePreview() {
  era += 1;
  const stream = preview;
  preview = null;
  stream?.getTracks().forEach((track) => track.stop());
}

export function claimPreview(stream: MediaStream, ticket: number): boolean {
  if (ticket !== era) {
    stream.getTracks().forEach((track) => track.stop());
    return false;
  }
  preview?.getTracks().forEach((track) => track.stop());
  preview = stream;
  return true;
}

export function enqueueCamera<T>(task: () => Promise<T>): Promise<T> {
  const run = chain.then(task, task);
  chain = run.then(
    () => undefined,
    () => undefined,
  );
  return run;
}

export async function cameraCount(): Promise<number> {
  if (!navigator.mediaDevices?.enumerateDevices) return 0;
  const devices = await navigator.mediaDevices.enumerateDevices();
  const ids = new Set(
    devices.filter((device) => device.kind === "videoinput" && device.deviceId).map((device) => device.deviceId),
  );
  return ids.size;
}

function handheld(): boolean {
  return navigator.maxTouchPoints > 1 && window.matchMedia("(pointer: coarse)").matches;
}

// A phone often lists only the open camera, so a handheld device still gets the button.
export function canFlip(count: number): boolean {
  return count > 1 || handheld();
}

export async function otherDeviceId(current?: string): Promise<string | undefined> {
  if (!current || !navigator.mediaDevices?.enumerateDevices) return undefined;
  const devices = await navigator.mediaDevices.enumerateDevices();
  return devices.find((device) => device.kind === "videoinput" && device.deviceId && device.deviceId !== current)?.deviceId;
}

export async function openVideo(target: Facing, avoidDeviceId?: string): Promise<MediaStreamTrack> {
  const stream = await navigator.mediaDevices.getUserMedia({ video: videoConstraints(target) });
  const track = stream.getVideoTracks()[0];
  if (!track) throw new Error("Could not start the camera.");
  const opened = track.getSettings().deviceId;
  if (!avoidDeviceId || opened !== avoidDeviceId) return track;
  const other = await otherDeviceId(avoidDeviceId);
  if (!other) return track;
  track.stop();
  const exact = await navigator.mediaDevices.getUserMedia({ video: { deviceId: { exact: other } } });
  const next = exact.getVideoTracks()[0];
  if (!next) throw new Error("Could not switch cameras.");
  return next;
}

export async function openCall(): Promise<MediaStream> {
  releasePreview();
  const requested = facing;
  const stream = await navigator.mediaDevices.getUserMedia({
    video: videoConstraints(requested),
    audio: true,
  });
  const track = stream.getVideoTracks()[0];
  if (track) rememberFacing(track, requested);
  noteDevices();
  return stream;
}

export function useCameras() {
  const [facingMode, setFacingMode] = useState(currentFacing);
  const [request, setRequest] = useState(cameraRequest);
  const [multiple, setMultiple] = useState(false);
  useEffect(() => {
    let cancelled = false;
    const refresh = () => {
      setFacingMode(currentFacing());
      setRequest(cameraRequest());
      void cameraCount().then((count) => {
        if (!cancelled) setMultiple(canFlip(count));
      });
    };
    refresh();
    const unsubscribe = subscribeCamera(refresh);
    navigator.mediaDevices?.addEventListener("devicechange", refresh);
    return () => {
      cancelled = true;
      unsubscribe();
      navigator.mediaDevices?.removeEventListener("devicechange", refresh);
    };
  }, []);
  return { facing: facingMode, request, multiple, mirror: facingMode !== "environment" };
}
