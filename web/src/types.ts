export type Kind = "guest" | "account";

export type Session = {
  access_token: string;
  user_id: string;
  kind: Kind;
  display_name: string;
  has_rating: boolean;
  rating?: number;
  wins?: number;
  losses?: number;
};

export type Profile = Omit<Session, "access_token">;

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
  countdown_seconds?: number;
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
  frame_url?: string | null;
  outline_url?: string | null;
  open_until?: string | null;
  rating_before?: number | null;
  rating_after?: number | null;
  target?: string;
  target_article?: string | null;
};

export type Outline = {
  cls: string;
  conf: number;
  mask: number[][];
};

export type Countdown = {
  game_id: string;
  seconds: number;
};

export type ServerMessage =
  | { type: "idle" }
  | { type: "queued" }
  | ({ type: "matched" | "solo" | "started" } & Game)
  | ({ type: "countdown" } & Countdown)
  | ({ type: "ended" } & RoundResult)
  | { type: "opponent_left" }
  | { type: "closed" };

export type SocketHandlers = {
  onIdle: () => void;
  onQueued: () => void;
  onPlay: (message: Game) => void;
  onCountdown: (message: Countdown) => void;
  onStarted: (message: Game) => void;
  onEnded: (message: RoundResult) => void;
  onOpponentLeft: () => void;
  onClosed: () => void;
  onUnauthorized: () => void;
};

export type Screen = "lobby" | "board" | "profile" | "play";
