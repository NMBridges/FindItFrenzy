K_FACTOR = 32
START_RATING = 1000


def expected(rating: float, opponent: float) -> float:
    return 1 / (1 + 10 ** ((opponent - rating) / 400))


def apply(rating_a: int, rating_b: int, winner_id: str, player_a: str) -> tuple[int, int]:
    score_a = 1 if winner_id == player_a else 0
    next_a = int(round(rating_a + K_FACTOR * (score_a - expected(rating_a, rating_b))))
    next_b = int(round(rating_b + K_FACTOR * ((1 - score_a) - expected(rating_b, rating_a))))
    return next_a, next_b
