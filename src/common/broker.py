import os

RABBIT_URL = os.environ.get("RABBIT_URL", "amqp://guest:guest@127.0.0.1:5672/")
# Quorum queues. Each replaced a classic queue of another name, which cannot be redeclared as quorum.
SCAN_QUEUE = "scan.jobs"
LOBBY_QUEUE = "lobby.events"
# Round results now go from each cell to the global API over HTTPS, so leaderboard.rounds is gone too.
LEGACY_QUEUES = ("scan", "lobby.handler", "round.handler", "leaderboard.results", "leaderboard.rounds")
