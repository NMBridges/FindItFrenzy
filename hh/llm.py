import os
import re

import httpx

SYSTEM = (
    "Reply with one short household object a person could hold up or point a camera at inside a home. "
    "Use one to three words. No people, pets, or abstract nouns. No punctuation or explanation."
)


def _phrase(text: str) -> str:
    line = text.strip().splitlines()[0] if text.strip() else ""
    cleaned = re.sub(r"[^A-Za-z0-9 \-]", "", line)
    words = [word for word in cleaned.split() if word.lower() not in {"a", "an", "the"}]
    words = words[:3]
    if not words:
        raise RuntimeError("The model returned an empty object.")
    return " ".join(words)[:64]


async def choose_target() -> str:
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
    return _phrase(body["choices"][0]["message"]["content"])
