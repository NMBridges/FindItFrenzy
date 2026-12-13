import { motion } from "framer-motion";
import type { RatingRow } from "../types";

type LeaderboardProps = {
  rows: RatingRow[];
  loading: boolean;
  guest: boolean;
  onAccount: () => void;
};

const PREVIEW = 5;
const FADED = 4;

export function Leaderboard({ rows, loading, guest, onAccount }: LeaderboardProps) {
  const shown = guest ? rows.slice(0, PREVIEW) : rows;
  const faded = guest ? rows.slice(PREVIEW, PREVIEW + FADED) : [];
  return (
    <section className="board">
      {loading ? <p>Loading…</p> : null}
      <table>
        <Columns />
        <thead>
          <tr><th>Player</th><th>Rating</th><th>Wins</th><th>Losses</th></tr>
        </thead>
        <Rows rows={shown} />
      </table>
      {guest && !loading ? (
        <div className="board-gate">
          {faded.length ? (
            <table aria-hidden="true">
              <Columns />
              <Rows rows={faded} />
            </table>
          ) : null}
          <motion.div
            className="board-overlay"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            transition={{ duration: 0.6, ease: "easeOut" }}
          >
            <p>Create an account to keep track of your stats</p>
            <button type="button" onClick={onAccount}>Create account</button>
          </motion.div>
        </div>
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
