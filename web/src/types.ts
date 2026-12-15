export type Kind = "guest" | "account";

export type Session = {
  access_token: string;
  user_id: string;
  kind: Kind;
  display_name: string;
};

export type DuelRecord = {
  rating: number;
  wins: number;
  losses: number;
};

export type SoloRecord = {
  difficulty: string;
  wins: number;
  losses: number;
};

export type Profile = Omit<Session, "access_token"> & {
  duel?: DuelRecord;
  solo?: SoloRecord[];
};

export type RatingRow = {
  user_id: string;
  display_name: string;
  rating: number;
  wins: number;
  losses: number;
};

export type Leaderboard = {
  ratings: RatingRow[];
};

export type RoundSummary = {
  round_id: string;
  lobby_id: string;
  status: string;
  target: string;
  kind: string;
  created_at: string;
  user_won: boolean;
};

export type RoundPage = {
  rounds: RoundSummary[];
};

export type Participant = {
  user_id: string;
  display_name: string;
};

export type Game = {
  game_id: string;
  round_id?: string;
  target: string;
  // "a" or "an", or null when the target takes no article, as with "keys".
  target_article?: string | null;
  solo: boolean;
  participants?: Participant[];
  pool?: string;
  difficulty?: string;
  limit_seconds?: number;
  deadline_at?: string;
  starts_at?: string;
  live?: boolean;
};

export type RoundResult = {
  game_id: string;
  round_id?: string;
  solo: boolean;
  winner_id?: string | null;
  end_reason?: string | null;
  outcome?: string;
  you_won: boolean;
  you_kicked: boolean;
  kicked_user_id?: string | null;
  frame_url?: string | null;
  outline_url?: string | null;
  open_until?: string | null;
  rating_before?: number | null;
  rating_after?: number | null;
  ratings?: Record<string, { before: number | null; after: number | null }>;
  target?: string;
  target_article?: string | null;
};

export type Rematch = {
  game_id: string;
  waiting: boolean;
  voted_by?: string | null;
  voters: string[];
  needed: string[];
};

export type Outline = {
  cls: string;
  conf: number;
  mask: number[][];
};

export type Countdown = {
  game_id: string;
  round_id?: string;
  starts_at: string;
};

export type MatchingMessage =
  | { type: "idle" }
  | { type: "queued" }
  | { type: "ready"; game_id: string; solo: boolean }
  | { type: "error"; detail: string };

export type LobbyMessage =
  | ({ type: "round" | "started" } & Game)
  | ({ type: "countdown_start" } & Countdown)
  | ({ type: "ended" } & RoundResult)
  | { type: "opponent_left"; game_id?: string; user_id?: string }
  | { type: "closed"; game_id?: string }
  | { type: "error"; detail: string }
  | ({ type: "rematch" } & Rematch);

export type ClientMessage = { type: "rematch"; game_id: string; difficulty?: string };

export type MatchingHandlers = {
  onIdle: () => void;
  onQueued: () => void;
  onReady: (message: { game_id: string; solo: boolean }) => void;
  onError: (detail: string) => void;
  onUnauthorized: () => void;
};

export type LobbyHandlers = {
  onRound: (message: Game) => void;
  onCountdown: (message: Countdown) => void;
  onStarted: (message: Game) => void;
  onEnded: (message: RoundResult) => void;
  onOpponentLeft: (userId: string) => void;
  onClosed: () => void;
  onRematch: (message: Rematch) => void;
  onError: (detail: string) => void;
  onUnauthorized: () => void;
};

export type Screen = "lobby" | "board" | "profile" | "play";
