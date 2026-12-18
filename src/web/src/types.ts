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
  has_frame?: boolean;
};

export type RoundPage = {
  rounds: RoundSummary[];
};

export type LobbySummary = {
  lobby_id: string;
  kind: string;
  status: string;
  difficulty: string;
  created_at: string;
  members: string[];
  rounds: number;
};

export type LobbyList = {
  lobbies: LobbySummary[];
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
  kind?: string;
  participants?: Participant[];
  pool?: string;
  difficulty?: string;
  limit_seconds?: number;
  deadline_at?: string;
  starts_at?: string;
  live?: boolean;
};

export type RatingChange = { before: number | null; after: number | null };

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
  target?: string;
  target_article?: string | null;
};

// The leaderboard applies a round's result after the round ends. Solo rounds carry no ratings.
export type RatingsEvent = {
  game_id: string;
  round_id: string;
  ratings: Record<string, RatingChange>;
};

// The winning picture, published once its upload finishes. The round has already ended.
export type VictoryEvent = {
  game_id: string;
  round_id: string;
  frame_url: string;
  outline_url: string;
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

export type ScanChannel = "object" | "nsfw";

export type ScanMark = "pending" | "miss" | "hit";

export type ScanFrame = {
  ts: number;
  object: ScanMark;
  nsfw: ScanMark;
};

export type FrameEvent = {
  type: "frame";
  ts: number;
  round_id: string;
};

export type ScanEvent = {
  type: "scan";
  ts: number;
  round_id: string;
  channel: ScanChannel;
  hit: boolean;
};

export type MatchmakingMessage =
  | { type: "idle" }
  | { type: "queued" }
  | { type: "ready"; game_id: string; solo: boolean }
  | { type: "error"; detail: string };

export type LobbyMessage =
  | ({ type: "round" | "started" } & Game)
  | ({ type: "countdown_start" } & Countdown)
  | { type: "warming_engine"; game_id?: string }
  | ({ type: "ended" } & RoundResult)
  | ({ type: "victory" } & VictoryEvent)
  | ({ type: "ratings" } & RatingsEvent)
  | { type: "opponent_left"; game_id?: string; user_id?: string }
  | { type: "participants"; game_id: string; participants: Participant[] }
  | { type: "closed"; game_id?: string }
  | { type: "error"; detail: string }
  | ({ type: "rematch" } & Rematch);

// What the scanner sends a player over the call's data channel.
export type TraceMessage = FrameEvent | ScanEvent;

export type ClientMessage = { type: "rematch"; game_id: string; difficulty?: string };

export type MatchmakingHandlers = {
  onIdle: () => void;
  onQueued: () => void;
  onReady: (message: { game_id: string; solo: boolean; gateway_url?: string }) => void;
  onError: (detail: string) => void;
  onUnauthorized: () => void;
};

export type LobbyHandlers = {
  onRound: (message: Game) => void;
  onCountdown: (message: Countdown) => void;
  onWarming: () => void;
  onStarted: (message: Game) => void;
  onEnded: (message: RoundResult) => void;
  onVictory: (message: VictoryEvent) => void;
  onRatings: (message: RatingsEvent) => void;
  onOpponentLeft: (userId: string) => void;
  onParticipants: (gameId: string, participants: Participant[]) => void;
  onClosed: () => void;
  onMissing?: () => void;
  onRematch: (message: Rematch) => void;
  onError: (detail: string) => void;
  onUnauthorized: () => void;
};

export type Screen = "lobby" | "board" | "profile" | "play" | "privacy" | "terms";
