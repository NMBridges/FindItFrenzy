from datetime import timedelta

SOLO_LIMITS = {
    "impossible": 15,
    "hard": 30,
    "medium": 60,
    "easy": 120,
}
DUEL_LIMIT = 120
# An open lobby picks one of the solo limits. This is the one it gets when it picks none.
OPEN_DIFFICULTY = "easy"
OPEN_ROOM = timedelta(minutes=5)
COUNTDOWN_SECONDS = 3
# Call metadata of a participant the lobby has admitted. The scanner reads nobody else.
PLAYER = "player"
REMATCH_TTL = 600


def iso(value):
    if value is None:
        return None
    return value.isoformat()


def participants_payload(lobby_id, members) -> dict:
    return {
        "game_id": str(lobby_id),
        "participants": [
            {"user_id": str(row["user_id"]), "display_name": row["display_name"] or "Player"}
            for row in members
        ],
    }


def play_payload(lobby, rnd, members) -> dict:
    participants = participants_payload(lobby["id"], members)["participants"]
    payload = {
        "game_id": str(lobby["id"]),
        "round_id": str(rnd["id"]),
        "target": rnd["target_text"],
        "target_article": rnd["target_article"],
        "participants": participants,
        "solo": lobby["kind"] == "solo",
        "kind": lobby["kind"],
        "pool": lobby["pool"],
    }
    if rnd["difficulty"]:
        payload["difficulty"] = rnd["difficulty"]
    if rnd["limit_seconds"] is not None:
        payload["limit_seconds"] = rnd["limit_seconds"]
        payload["deadline_at"] = iso(deadline(rnd))
    return payload


def deadline(rnd):
    if rnd["live_at"] is None or rnd["limit_seconds"] is None:
        return None
    return rnd["live_at"] + timedelta(seconds=rnd["limit_seconds"])


def frame_url(round_id) -> str:
    return f"/api/rounds/{round_id}/frame"


def outline_url(round_id) -> str:
    return f"/api/rounds/{round_id}/outline"


def victory_payload(rnd) -> dict:
    """The picture for a round whose winning frame is now stored."""
    return {
        "game_id": str(rnd["lobby_id"]),
        "round_id": str(rnd["id"]),
        "frame_url": frame_url(rnd["id"]),
        "outline_url": outline_url(rnd["id"]),
    }


def ended_payload(lobby, rnd, open_until, kicked_id=None) -> dict:
    # The find ends the round before the upload. The picture is added by a victory event
    # once it is stored, which is when has_frame becomes true.
    found = rnd["end_reason"] == "found" and bool(rnd.get("has_frame"))
    winner = str(rnd["winner_id"]) if rnd["winner_id"] else None
    return {
        "game_id": str(lobby["id"]),
        "round_id": str(rnd["id"]),
        "solo": lobby["kind"] == "solo",
        "winner_id": winner,
        "end_reason": rnd["end_reason"],
        "outcome": rnd["end_reason"],
        "kicked_user_id": str(kicked_id) if kicked_id else None,
        "frame_url": frame_url(rnd["id"]) if found else None,
        "outline_url": outline_url(rnd["id"]) if found else None,
        "open_until": iso(open_until),
        "target": rnd["target_text"],
        "target_article": rnd["target_article"],
    }
