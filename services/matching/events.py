import json
from datetime import timedelta

from hh.gen import matchup_pb2

SOLO_LIMITS = {
    "impossible": 15,
    "hard": 30,
    "medium": 60,
    "easy": 120,
}
OPEN_ROOM = timedelta(minutes=5)
COUNTDOWN_SECONDS = 3


def iso(value):
    if value is None:
        return None
    return value.isoformat()


def event(kind: str, payload: dict) -> matchup_pb2.GameEvent:
    return matchup_pb2.GameEvent(type=kind, payload_json=json.dumps(payload))


def advisory_key(user_id) -> int:
    return user_id.int & 0x7FFFFFFFFFFFFFFF


def play_payload(lobby, rnd, names, participant_ids) -> tuple[str, dict]:
    participants = [
        {"user_id": str(uid), "display_name": names.get(str(uid), "Player")}
        for uid in participant_ids
    ]
    payload = {
        "game_id": str(lobby["id"]),
        "round_id": str(rnd["id"]),
        "target": rnd["target_text"],
        "target_article": rnd["target_article"],
        "participants": participants,
        "solo": lobby["kind"] == "solo",
        "pool": lobby["pool"],
    }
    if rnd["difficulty"]:
        payload["difficulty"] = rnd["difficulty"]
        payload["limit_seconds"] = rnd["limit_seconds"]
        payload["deadline_at"] = iso(rnd["deadline_at"])
    kind = "solo" if lobby["kind"] == "solo" else "matched"
    return kind, payload


def ended_payload(lobby, rnd, user_id, you_kicked: bool, open_until, rating_before, rating_after) -> dict:
    frame = f"/api/lobbies/{lobby['id']}/rounds/{rnd['id']}/frame" if rnd["victory_frame_key"] else None
    outline = f"/api/lobbies/{lobby['id']}/rounds/{rnd['id']}/outline" if rnd["victory_outline_key"] else None
    winner = str(rnd["winner_id"]) if rnd["winner_id"] else None
    return {
        "game_id": str(lobby["id"]),
        "round_id": str(rnd["id"]),
        "solo": lobby["kind"] == "solo",
        "winner_id": winner,
        "end_reason": rnd["end_reason"],
        "outcome": rnd["end_reason"],
        "you_won": winner is not None and winner == str(user_id),
        "you_kicked": you_kicked,
        "frame_url": frame,
        "outline_url": outline,
        "open_until": iso(open_until),
        "rating_before": rating_before,
        "rating_after": rating_after,
        "target": rnd["target_text"],
        "target_article": rnd["target_article"],
    }
