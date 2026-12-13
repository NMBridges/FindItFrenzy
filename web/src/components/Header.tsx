import type { Profile } from "../types";

type HeaderProps = {
  user: Profile | null;
  onBack?: () => void;
  onBoard: () => void;
  onProfile: () => void;
};

export function Header({ user, onBack, onBoard, onProfile }: HeaderProps) {
  return (
    <header>
      {onBack ? (
        <button type="button" className="back" onClick={onBack}>
          <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <path d="M15 18l-6-6 6-6" />
          </svg>
          Back
        </button>
      ) : null}
      <button type="button" className="secondary" onClick={onBoard}>Leaderboard</button>
      {user?.kind === "account" ? (
        <button type="button" className="secondary" onClick={onProfile}>Profile</button>
      ) : null}
    </header>
  );
}
