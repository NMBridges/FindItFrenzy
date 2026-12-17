import { motion } from "framer-motion";
import { haptic } from "../haptics";

type AnyProps = Record<string, unknown>;

// framer-motion caches each motion component, so this is the same component the app renders.
const motionButton: unknown = motion.button;

export function withHaptics(type: unknown, props: AnyProps): AnyProps {
  if ((type !== "button" && type !== motionButton) || typeof props?.onClick !== "function") return props;
  const original = props.onClick as (event: MouseEvent) => void;
  return {
    ...props,
    onClick: (event: MouseEvent) => {
      haptic("nudge");
      original(event);
    },
  };
}
