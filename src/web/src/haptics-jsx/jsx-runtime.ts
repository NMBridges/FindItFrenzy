export { Fragment } from "react";
export type { JSX } from "react/jsx-runtime";
import { jsx as _jsx, jsxs as _jsxs } from "react/jsx-runtime";
import { withHaptics } from "./wrap";

type AnyProps = Record<string, unknown>;

export function jsx(type: unknown, props: AnyProps, key?: string) {
  return _jsx(type as never, withHaptics(type, props), key);
}

export function jsxs(type: unknown, props: AnyProps, key?: string) {
  return _jsxs(type as never, withHaptics(type, props), key);
}
