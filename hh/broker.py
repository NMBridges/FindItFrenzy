import os

RABBIT_URL = os.environ.get("RABBIT_URL", "amqp://guest:guest@127.0.0.1:5672/")
JOBS_QUEUE = "jobs"
NSFW_QUEUE = "nsfw_jobs"
QUEUE_EXPIRES_MS = 120_000


def latest_queue_arguments() -> dict:
    return {
        "x-max-length": 1,
        "x-overflow": "drop-head",
        "x-expires": QUEUE_EXPIRES_MS,
    }


def jobs_queue_arguments() -> dict:
    return {}


def frames_queue(session_id: str) -> str:
    return f"frames.{session_id}"
