import { AnimatePresence, MotionConfig, motion } from "framer-motion";
import type { Profile } from "../types";

type HeaderProps = {
  user: Profile | null;
  wordmark: boolean;
  onBack?: () => void;
  onHome: () => void;
  onBoard: () => void;
  onProfile: () => void;
  onAccount: () => void;
  onLobbies: () => void;
};

export function Header({ user, wordmark, onBack, onHome, onBoard, onProfile, onAccount, onLobbies }: HeaderProps) {
  return (
    <header>
      <div className="header-start">
        {wordmark ? (
          <button type="button" className="home" onClick={onHome} aria-label="Find it Frenzy home">
            <img className="wordmark" src="/wordmark.svg" alt="Find it Frenzy" />
          </button>
        ) : null}
        <MotionConfig reducedMotion="user">
          <AnimatePresence initial={false}>
            {onBack ? (
              <motion.button
                key="back"
                type="button"
                className="back"
                onClick={onBack}
                initial={{ opacity: 0, x: 8 }}
                animate={{ opacity: 1, x: 0 }}
                exit={{ opacity: 0, x: 8 }}
                transition={{ duration: 0.18, ease: "easeOut" }}
              >
                <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                  <path d="M15 18l-6-6 6-6" />
                </svg>
                <span className="back-label">Back</span>
              </motion.button>
            ) : null}
          </AnimatePresence>
        </MotionConfig>
      </div>
      <div className="header-actions">
        {user?.kind === "account" ? (
          <button type="button" className="secondary" onClick={onLobbies}>View lobbies</button>
        ) : user ? (
          <button type="button" className="secondary" onClick={onAccount}>Create account</button>
        ) : null}
        <button type="button" className="secondary" onClick={onBoard}>Leaderboard</button>
        {user?.kind === "account" ? (
          <button type="button" className="secondary" onClick={onProfile}>Profile</button>
        ) : null}
      </div>
    </header>
  );
}
