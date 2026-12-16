import os

RABBIT_URL = os.environ.get("RABBIT_URL", "amqp://guest:guest@127.0.0.1:5672/")
SCAN_QUEUE = "scan"
RESULTS_QUEUE = "leaderboard.results"
