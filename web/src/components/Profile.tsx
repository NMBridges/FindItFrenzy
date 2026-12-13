import type { Profile as Player } from "../types";

type ProfileProps = {
  user: Player;
  loggingOut: boolean;
  onLogout: () => void;
};

export function Profile({ user, loggingOut, onLogout }: ProfileProps) {
  return (
    <section className="panel profile">
      <h2>{user.display_name}</h2>
      {user.has_rating ? (
        <p className="muted">{user.rating} elo · {user.wins} wins · {user.losses} losses</p>
      ) : (
        <p className="muted">Play a ranked match to get a rating.</p>
      )}
      <button type="button" className="secondary" onClick={onLogout} disabled={loggingOut}>Log out</button>
    </section>
  );
}
