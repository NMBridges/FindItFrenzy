import os
import re

from typing import NamedTuple

import httpx

SYSTEM = (
    "Reply with one short household object a person could hold up or point a camera at inside a home. "
    "Name it in one to three words, with \"a\" or \"an\" in front when the object takes one, "
    "as in \"a water bottle\", \"an ice pack\" or \"keys\". "
    "No people, pets, or abstract nouns. No punctuation or explanation."
)


class Target(NamedTuple):
    # "a" or "an", or None for an object that takes no article, such as "keys".
    article: str | None
    name: str


def _target(text: str) -> Target:
    line = text.strip().splitlines()[0] if text.strip() else ""
    cleaned = re.sub(r"[^A-Za-z0-9 \-]", "", line)
    words = cleaned.split()
    article = None
    if words and words[0].lower() in {"a", "an", "the"}:
        lead = words.pop(0).lower()
        if lead != "the":
            article = lead
    words = words[:3]
    if not words:
        raise RuntimeError("The model returned an empty object.")
    return Target(article, " ".join(words)[:64])


async def choose_target() -> Target:
    base = os.environ.get("LLM_BASE_URL", "").rstrip("/")
    if not base:
        raise RuntimeError("LLM_BASE_URL is not set")
    key = os.environ.get("LLM_API_KEY", "")
    model = os.environ.get("LLM_MODEL", "gpt-4o-mini")
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post(
            f"{base}/chat/completions",
            headers=headers,
            json={
                "model": model,
                "temperature": 1,
                "messages": [
                    {"role": "system", "content": SYSTEM},
                    {"role": "user", "content": "Name the object."},
                ],
            },
        )
        response.raise_for_status()
        body = response.json()
    return _target(body["choices"][0]["message"]["content"])
