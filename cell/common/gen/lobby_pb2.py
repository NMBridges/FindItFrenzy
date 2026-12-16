# Mirrors proto/lobby.proto. The Docker images regenerate this file with protoc.
from common.gen._build import build, field

build(
    globals(),
    "lobby_pb2",
    "lobby.proto",
    "househunt.lobby",
    {
        "UserLobbiesRequest": [field("user_id", 1, "string")],
        "LobbySummary": [
            field("lobby_id", 1, "string"),
            field("kind", 2, "string"),
            field("status", 3, "string"),
            field("difficulty", 4, "string"),
            field("created_at", 5, "string"),
            field("members", 6, "string", repeated=True),
            field("rounds", 7, "int32"),
        ],
        "LobbyList": [field("lobbies", 1, "LobbySummary", repeated=True)],
        "Empty": [],
        "CreateRequest": [
            field("kind", 1, "string"),
            field("pool", 2, "string"),
            field("user_ids", 3, "string", repeated=True),
            field("difficulty", 4, "string"),
            field("idempotency_key", 5, "string"),
            field("display_names", 6, "string", repeated=True),
        ],
        "LobbyRequest": [
            field("lobby_id", 1, "string"),
            field("user_id", 2, "string"),
            field("display_name", 3, "string"),
        ],
        "ReplayRequest": [
            field("lobby_id", 1, "string"),
            field("user_id", 2, "string"),
            field("after_seq", 3, "int64"),
        ],
        "EventList": [
            field("events", 1, "GameEvent", repeated=True),
            field("last_seq", 2, "int64"),
        ],
        "LobbyInfo": [
            field("lobby_id", 1, "string"),
            field("kind", 2, "string"),
            field("status", 3, "string"),
            field("participants", 5, "string", repeated=True),
            field("pool", 7, "string"),
        ],
        "JoinCredentials": [field("url", 1, "string"), field("token", 2, "string")],
        "GameEvent": [
            field("type", 1, "string"),
            field("payload_json", 2, "string"),
            field("seq", 3, "int64"),
            field("user_id", 4, "string"),
        ],
    },
    {
        "Lobby": [
            ("Create", "CreateRequest", "LobbyInfo", False),
            ("GetCredentials", "LobbyRequest", "JoinCredentials", False),
            ("Replay", "ReplayRequest", "EventList", False),
            ("ListForUser", "UserLobbiesRequest", "LobbyList", False),
        ],
    },
)
