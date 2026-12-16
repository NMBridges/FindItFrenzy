import { useState } from "react";
import { useCameras } from "../call/camera";

export function FlipCamera({ onFlip }: { onFlip: () => void | Promise<void> }) {
  const { multiple } = useCameras();
  const [busy, setBusy] = useState(false);
  if (!multiple) return null;
  return (
    <button
      type="button"
      className="flip-camera"
      aria-label="Flip camera"
      disabled={busy}
      onClick={() => {
        setBusy(true);
        void Promise.resolve(onFlip()).finally(() => setBusy(false));
      }}
    >
      <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M16 4h4v4" />
        <path d="M20 4l-5.5 5.5a6 6 0 0 0-8.5 6.5" />
        <path d="M8 20H4v-4" />
        <path d="M4 20l5.5-5.5a6 6 0 0 0 8.5-6.5" />
      </svg>
    </button>
  );
}
