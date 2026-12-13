import { motion } from "framer-motion";
import { useEffect, useState } from "react";
import type { Outline } from "../types";
import { maskVertices } from "../victory";

type VictoryFrameProps = {
  frame: Blob;
  outline: Outline | null;
};

export function VictoryFrame({ frame, outline }: VictoryFrameProps) {
  const [url, setUrl] = useState("");
  useEffect(() => {
    const next = URL.createObjectURL(frame);
    setUrl(next);
    return () => URL.revokeObjectURL(next);
  }, [frame]);
  const points = maskVertices(outline?.mask ?? []);
  const polygon = points.length >= 3 ? points.map((point) => `${point[0]},${point[1]}`).join(" ") : "";
  if (!url) return null;
  return (
    <div className="victory">
      <motion.img
        src={url}
        alt="Winning frame"
        initial={{ opacity: 0, scale: 1.08 }}
        animate={{ opacity: 1, scale: 1 }}
        transition={{ duration: 0.55, ease: "easeOut" }}
      />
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
    </div>
  );
}
