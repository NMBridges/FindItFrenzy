export { Fragment } from "react";
export type { JSX } from "react/jsx-runtime";
import { jsxDEV as _jsxDEV } from "react/jsx-dev-runtime";
import { withHaptics } from "./wrap";

type AnyProps = Record<string, unknown>;
type Source = { fileName: string; lineNumber: number; columnNumber: number };

export function jsxDEV(
  type: unknown,
  props: AnyProps,
  key: string | undefined,
  isStatic: boolean,
  source?: Source,
  self?: unknown,
) {
  return _jsxDEV(type as never, withHaptics(type, props), key, isStatic, source as never, self);
}
