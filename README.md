# Find it Frenzy

A webcam game. Two players are matched over video and asked to find the same object. The first to show it to their camera wins. There is also a solo mode against the clock.

An object detector watches each video feed to decide the winner. `SEGMENTER=yoloe` (the default) uses YOLOE. `SEGMENTER=sam3` uses Meta SAM 3 (`facebook/sam3`), which needs `HF_TOKEN` after you accept the Hugging Face license. `SEGMENTER=florence2` uses Microsoft Florence-2-base (`florence-community/Florence-2-base`). Players with an account get a rating and a place on the leaderboard.

The frontend is React (`web/`). The backend is a set of Python services (`services/`). Run everything locally with `./scripts/dev.sh`.
