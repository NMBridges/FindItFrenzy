import asyncio
import logging
import os
import random
import re
from abc import ABC, abstractmethod
from typing import NamedTuple

import httpx

log = logging.getLogger("find_it_frenzy.llm")

# A round waits on this before it can start, so a slow model falls back quickly.
LLM_TIMEOUT = float(os.environ.get("LLM_TIMEOUT", "8"))

SYSTEM = (
    "Reply with one short household object a person could hold up or point a camera at inside a home. "
    "Name it in one to three words, with \"a\" or \"an\" in front when the object takes one, "
    "as in \"a water bottle\", \"an ice pack\" or \"keys\". "
    "No people, pets, or abstract nouns. No punctuation or explanation."
)

OBJECTS = [
    "a water bottle",
    "a coffee mug",
    "a spoon",
    "a fork",
    "a book",
    "a shoe",
    "a toothbrush",
    "a remote control",
    "a cell phone",
    "scissors",
    "a banana",
    "a backpack",
    "a pillow",
    "a towel",
    "a pen",
    "sunglasses",
    "a hat",
    "a bowl",
    "keys",
    "headphones",
    "an apple",
    "an egg",
    "a plate",
    "a frying pan",
    "a cutting board",
    "a spatula",
    "a can opener",
    "an oven mitt",
    "a toaster",
    "a salt shaker",
    "a jar",
    "a kitchen knife",
    "a laptop",
    "a wallet",
    "a lamp",
    "a candle",
    "a picture frame",
    "an umbrella",
    "a suitcase",
    "a belt",
    "a sock",
    "a comb",
    "a hair dryer",
    "a broom",
    "a vacuum cleaner",
    "a toilet paper roll",
    "a sponge",
    "a trash can",
    "a laundry basket",
    "a clothes hanger",
]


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


class TargetGenerator(ABC):
    @abstractmethod
    async def choose_target(self) -> Target:
        raise NotImplementedError


class LLMTargetGenerator(TargetGenerator):
    async def choose_target(self) -> Target:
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


class RandomTargetGenerator(TargetGenerator):
    async def choose_target(self) -> Target:
        return _target(random.choice(OBJECTS))


class FallbackTargetGenerator(TargetGenerator):
    """Asks the model, and picks from the fixed list when the model is down or answers badly."""

    def __init__(self, primary: TargetGenerator):
        self.primary = primary

    async def choose_target(self) -> Target:
        try:
            return await asyncio.wait_for(self.primary.choose_target(), timeout=LLM_TIMEOUT)
        except Exception:
            log.warning("target model failed, choosing from the fixed list", exc_info=True)
            return await RandomTargetGenerator().choose_target()


def generator() -> TargetGenerator:
    if os.environ.get("LLM_BASE_URL", "").strip():
        return FallbackTargetGenerator(LLMTargetGenerator())
    return RandomTargetGenerator()
