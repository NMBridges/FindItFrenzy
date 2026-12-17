import { WebHaptics, type HapticInput } from "web-haptics";

let haptics: WebHaptics | null = null;

export function getHaptics(): WebHaptics | null {
  if (typeof window === "undefined") return null;
  if (!haptics) haptics = new WebHaptics();
  return haptics;
}

export function haptic(input: HapticInput) {
  void getHaptics()?.trigger(input);
}
