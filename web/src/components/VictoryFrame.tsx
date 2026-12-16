import { motion } from "framer-motion";
import { useEffect, useRef, useState, type CSSProperties } from "react";
import type { Outline } from "../types";
import { captionOnTop, captionPrompt, loadCaptionFonts, maskVertices, paintCaption, renderShare } from "../victory";

type VictoryFrameProps = {
  frame: Blob;
  outline: Outline | null;
  // The object the viewer found. Set only for the winner, who can then caption and copy the image.
  found?: string;
  // The article that goes with the found object, if it takes one.
  article?: string | null;
  // Drains the colour from everything but the outlined object. Set for viewers who did not win.
  grayscale?: boolean;
};

const ENTRANCE = {
  initial: { opacity: 0, scale: 1.08 },
  animate: { opacity: 1, scale: 1 },
  transition: { duration: 0.55, ease: "easeOut" },
} as const;
const CAPTIONS_KEY = "finditfrenzy.captions";
const NO_MASK: number[][] = [];
const COPY_LABELS = {
  idle: "Copy image",
  busy: "Copying…",
  done: "Copied!",
  failed: "Couldn’t copy",
};

// Captions show unless the viewer has switched them off.
function storedCaptions() {
  try {
    return window.localStorage.getItem(CAPTIONS_KEY) !== "off";
  } catch {
    return true;
  }
}

export function VictoryFrame({ frame, outline, found, article = null, grayscale = false }: VictoryFrameProps) {
  const [url, setUrl] = useState("");
  const [size, setSize] = useState<{ width: number; height: number } | null>(null);
  const [captions, setCaptions] = useState(storedCaptions);
  const [copy, setCopy] = useState<keyof typeof COPY_LABELS>("idle");
  useEffect(() => {
    const next = URL.createObjectURL(frame);
    setUrl(next);
    return () => URL.revokeObjectURL(next);
  }, [frame]);
  useEffect(() => {
    if (copy !== "done" && copy !== "failed") return undefined;
    const timer = window.setTimeout(() => setCopy("idle"), 2000);
    return () => window.clearTimeout(timer);
  }, [copy]);
  const mask = outline?.mask ?? NO_MASK;
  const points = maskVertices(mask);
  const polygon = points.length >= 3 ? points.map((point) => `${point[0]},${point[1]}`).join(" ") : "";
  const clip = points.length >= 3 ? `polygon(${points.map((point) => `${point[0] * 100}% ${point[1] * 100}%`).join(", ")})` : "";
  const caption = found && captions ? found : null;

  function toggleCaptions() {
    const next = !captions;
    setCaptions(next);
    try {
      window.localStorage.setItem(CAPTIONS_KEY, next ? "on" : "off");
    } catch {
      // Without storage the choice still holds until the page reloads.
    }
  }

  function copyImage() {
    setCopy("busy");
    try {
      // The item is created inside the click, with the image still rendering, because Safari only allows that.
      const item = new ClipboardItem({ "image/png": renderShare(frame, mask, caption, article) });
      navigator.clipboard.write([item]).then(() => setCopy("done"), () => setCopy("failed"));
    } catch {
      setCopy("failed");
    }
  }

  if (!url) return null;
  return (
    <div className="victory" style={size ? ({ "--frame-ratio": size.width / size.height } as CSSProperties) : undefined}>
      <motion.img
        src={url}
        alt="Winning frame"
        className={grayscale ? "gray" : undefined}
        onLoad={(event) => setSize({ width: event.currentTarget.naturalWidth, height: event.currentTarget.naturalHeight })}
        {...ENTRANCE}
      />
      {grayscale && clip ? (
        // A colour copy of the frame, cut to the object. The cut sits on the wrapper so it stays put while the picture scales in.
        <div className="victory-color" style={{ clipPath: clip }} aria-hidden="true">
          <motion.img src={url} alt="" {...ENTRANCE} />
        </div>
      ) : null}
      {polygon ? (
        <svg className="victory-mask" viewBox="0 0 1 1" preserveAspectRatio="none" aria-hidden="true">
          <motion.polygon
            points={polygon}
            fill="rgb(244, 240, 232)"
            stroke="rgb(244, 240, 232)"
            strokeWidth={3}
            vectorEffect="non-scaling-stroke"
            strokeLinejoin="round"
            initial={{ pathLength: 0, fillOpacity: 0 }}
            animate={{ pathLength: 1, fillOpacity: 0.45 }}
            transition={{
              pathLength: { duration: 0.9, ease: "easeInOut" },
              fillOpacity: { duration: 0.35, delay: 0.6 },
            }}
          />
        </svg>
      ) : null}
      {caption && size ? <Caption width={size.width} height={size.height} mask={mask} word={caption} article={article} /> : null}
      {found ? (
        // The controls keep to the edge the caption does not use, whether or not it is showing.
        <div className={captionOnTop(mask) ? "victory-tools low" : "victory-tools"}>
          <button type="button" className="switch" role="switch" aria-checked={captions} onClick={toggleCaptions}>
            <span className="switch-track" aria-hidden="true">
              <span className="switch-thumb" />
            </span>
            Captions
          </button>
          <button type="button" className="export" disabled={copy === "busy"} onClick={copyImage}>
            <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <rect x="9" y="9" width="11" height="11" rx="2" />
              <path d="M5 15V6a2 2 0 0 1 2-2h9" />
            </svg>
            <span role="status">{COPY_LABELS[copy]}</span>
          </button>
        </div>
      ) : null}
    </div>
  );
}

type CaptionProps = {
  width: number;
  height: number;
  mask: number[][];
  word: string;
  article: string | null;
};

// Painted with the same routine as the copied image, so the two always match.
function Caption({ width, height, mask, word, article }: CaptionProps) {
  const ref = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    let cancelled = false;
    void loadCaptionFonts().then(() => {
      const canvas = ref.current;
      if (cancelled || !canvas) return;
      canvas.width = width;
      canvas.height = height;
      const ctx = canvas.getContext("2d");
      if (ctx) paintCaption(ctx, width, height, mask, word, article);
    });
    return () => {
      cancelled = true;
    };
  }, [width, height, mask, word, article]);
  return (
    <motion.canvas
      ref={ref}
      className="caption"
      role="img"
      aria-label={`${captionPrompt(article)}${word}`}
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      transition={{ duration: 0.2 }}
    />
  );
}
