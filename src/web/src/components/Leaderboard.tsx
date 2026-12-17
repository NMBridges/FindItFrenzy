import { motion } from "framer-motion";
import { useState } from "react";
import { useLeaderboard } from "../queries";
import type { RatingRow } from "../types";
import { TimePicker } from "./TimePicker";

type LeaderboardProps = {
  guest: boolean;
  onAccount: () => void;
};

const PREVIEW = 5;
const FADED = 4;

export function Leaderboard({ guest, onAccount }: LeaderboardProps) {
  const [mode, setMode] = useState<"duel" | "solo">("duel");
  const [difficulty, setDifficulty] = useState("medium");
  const board = useLeaderboard(true, mode, mode === "solo" ? difficulty : "");
  const rows = board.data?.ratings || [];
  const shown = guest ? rows.slice(0, PREVIEW) : rows;
  const faded = guest ? rows.slice(PREVIEW, PREVIEW + FADED) : [];
  return (
    <section className="board">
      <div className="board-filters">
        <div className="mode-filter" role="group" aria-label="Leaderboard mode">
          <button type="button" className="filter" aria-pressed={mode === "duel"} onClick={() => setMode("duel")}>
            Duel
          </button>
          <TimePicker
            variant="filter"
            value={difficulty}
            active={mode === "solo"}
            onChange={(value) => {
              setDifficulty(value);
              setMode("solo");
            }}
          />
        </div>
      </div>
      {board.isPending ? <p>Loading…</p> : null}
      {board.isError ? <p className="error">{board.error instanceof Error ? board.error.message : "Could not load the leaderboard."}</p> : null}
      <div className={guest ? "board-rows fade" : "board-rows"}>
        <table>
          <Columns />
          <thead>
            <tr><th>Player</th><th>Rating</th><th>Wins</th><th>Losses</th></tr>
          </thead>
          <Rows rows={shown} />
        </table>
        {faded.length ? (
          <table aria-hidden="true">
            <Columns />
            <Rows rows={faded} />
          </table>
        ) : null}
      </div>
      {guest && !board.isPending ? (
        <motion.div
          className="board-cta"
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          transition={{ duration: 0.6, ease: "easeOut" }}
        >
          <p>Create an account to keep track of your stats</p>
          <button type="button" onClick={onAccount}>Create account</button>
        </motion.div>
      ) : null}
    </section>
  );
}

function Columns() {
  return (
    <colgroup>
      <col />
      <col className="stat" />
      <col className="stat" />
      <col className="stat" />
    </colgroup>
  );
}

function Rows({ rows }: { rows: RatingRow[] }) {
  return (
    <tbody>
      {rows.map((row) => (
        <tr key={row.user_id}>
          <td>{row.display_name}</td>
          <td>{row.rating}</td>
          <td>{row.wins}</td>
          <td>{row.losses}</td>
        </tr>
      ))}
    </tbody>
  );
}
