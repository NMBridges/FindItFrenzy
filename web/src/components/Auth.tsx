import { useState } from "react";
import type { UseMutationResult } from "@tanstack/react-query";
import type { Session } from "../types";

type AuthProps = {
  login: UseMutationResult<Session, Error, { email: string; password: string }>;
  register: UseMutationResult<Session, Error, { email: string; password: string; name: string }>;
  onReset: () => void;
  onClose: () => void;
};

export function Auth({ login, register, onReset, onClose }: AuthProps) {
  const [mode, setMode] = useState("register");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [name, setName] = useState("");
  const pending = login.isPending || register.isPending;
  const error = mode === "login" ? login.error : register.error;
  return (
    <form
      className="panel card"
      onSubmit={(event) => {
        event.preventDefault();
        onReset();
        if (mode === "login") login.mutate({ email, password });
        else register.mutate({ email, password, name });
      }}
    >
      <div className="tabs">
        <button type="button" className={mode === "register" ? "" : "secondary"} onClick={() => setMode("register")}>Create account</button>
        <button type="button" className={mode === "login" ? "" : "secondary"} onClick={() => setMode("login")}>Log in</button>
      </div>
      {mode === "register" ? (
        <label>Display name<input value={name} onChange={(event) => setName(event.target.value)} required /></label>
      ) : null}
      <label>Email<input type="email" value={email} onChange={(event) => setEmail(event.target.value)} required /></label>
      <label>Password<input type="password" value={password} onChange={(event) => setPassword(event.target.value)} required /></label>
      {error ? <p className="error">{error.message}</p> : null}
      <div className="row">
        <button type="submit" disabled={pending}>{mode === "login" ? "Log in" : "Create account"}</button>
        <button type="button" className="secondary" onClick={onClose}>Close</button>
      </div>
    </form>
  );
}
