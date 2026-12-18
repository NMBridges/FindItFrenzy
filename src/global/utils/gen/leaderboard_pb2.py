# Mirrors proto/leaderboard.proto. The Docker images regenerate this file with protoc.
from common.gen._build import build, field

build(
    globals(),
    "leaderboard_pb2",
    "leaderboard.proto",
    "househunt.leaderboard",
    {
        "TopRequest": [
            field("limit", 1, "int32"),
            field("mode", 2, "string"),
            field("difficulty", 3, "string"),
        ],
        "Rating": [
            field("user_id", 1, "string"),
            field("display_name", 2, "string"),
            field("rating", 3, "int32"),
            field("wins", 4, "int32"),
            field("losses", 5, "int32"),
        ],
        "TopResponse": [field("ratings", 1, "Rating", repeated=True)],
        "IngestRequest": [field("cell_id", 1, "string"), field("result_json", 2, "string")],
        "IngestResponse": [field("ratings_json", 1, "string")],
        "ListRoundsRequest": [
            field("user_id", 1, "string"),
            field("before_id", 2, "string"),
            field("limit", 3, "int32"),
            field("mode", 4, "string"),
        ],
        "RoundInfo": [
            field("round_id", 1, "string"),
            field("lobby_id", 2, "string"),
            field("status", 3, "string"),
            field("target", 4, "string"),
            field("kind", 5, "string"),
            field("mode", 6, "string"),
            field("created_at", 7, "string"),
            field("members", 8, "string", repeated=True),
            field("user_won", 9, "bool"),
            field("has_frame", 10, "bool"),
        ],
        "RoundList": [field("rounds", 1, "RoundInfo", repeated=True)],
        "VictoryRequest": [field("round_id", 1, "string"), field("user_id", 2, "string")],
        "VictoryResponse": [
            field("allowed", 1, "bool"),
            field("frame_key", 2, "string"),
            field("outline_key", 3, "string"),
        ],
        "AttachFrameRequest": [field("cell_id", 1, "string"), field("round_id", 2, "string")],
        "AttachFrameResponse": [],
    },
    {
        "Leaderboard": [
            ("Top", "TopRequest", "TopResponse", False),
            ("Ingest", "IngestRequest", "IngestResponse", False),
            ("ListRounds", "ListRoundsRequest", "RoundList", False),
            ("GetVictory", "VictoryRequest", "VictoryResponse", False),
            ("AttachFrame", "AttachFrameRequest", "AttachFrameResponse", False),
        ],
    },
)
