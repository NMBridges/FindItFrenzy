# Find it Frenzy

A webcam game. Two players are matched over video and asked to find the same object. The first to show it to their camera wins. There is also a solo mode against the clock.

An object detector watches each video feed to decide the winner. `SEGMENTER=yoloe` (the default) uses YOLOE. `SEGMENTER=sam3` uses Meta SAM 3 (`facebook/sam3`), which needs `HF_TOKEN` after you accept the Hugging Face license. `SEGMENTER=florence2` uses Microsoft Florence-2-base (`florence-community/Florence-2-base`). Players with an account get a rating and a place on the leaderboard.

The frontend is React (`src/web/`). The backend is a set of Python services in `src/global/services/` and `src/cell/services/`. Run everything locally with `./scripts/dev.sh`.

## Layout

The backend is split into one global layer and any number of regional cells.

- **Global layer.** The services are `account`, `leaderboard`, `matchmaking` and `gateway`, backed by one Postgres (`migrations/global`) and one RabbitMQ. This layer handles accounts, ratings, round history, the queue, and the registry of cells. Only `account` holds `JWT_PRIVATE_KEY`.
- **Cell.** The services are `lobby`, `cell_gateway` and the scanner workers, plus the cell's own Postgres (`migrations/cell`), RabbitMQ and LiveKit. A cell runs games from creation to the final result. It checks access tokens locally with `JWT_PUBLIC_KEY`, so it keeps running games when the global layer is down.

Matchmaking places each lobby in a cell. It picks a cell in the players' region with a recent heartbeat and room under its `CELL_LOBBY_CAP`, then sends players that cell's `CELL_GATEWAY_URL`. Players in different regions are paired after `CROSS_REGION_SECONDS`. Cells send round results to the global gateway through their outbox. Ingest is idempotent per round, so a result delivered twice is recorded once.

Victory frames live in one bucket under `victory/{round_id}.jpg`. Cells can only write new objects under `victory/`. The global API returns short presigned links to the frames.

The two layers call each other over HTTP with short tokens signed by `SERVICE_SECRET`. Every cell and the global layer use the same value.

Code for one layer lives in `src/global/` or `src/cell/`, each with its own `services/` and `utils/`. Code both layers use lives in `src/common/`. `global` is a Python keyword, so these folders are not packages. Each process runs with its layer folder and `src` on its path, for example `PYTHONPATH=src/global:src` for the global layer, so imports read `from services.matchmaking import cells`, `from utils import elo` and `from common import db`. A process in one layer cannot import the other layer's code.

## Deploying

Generate keys once with `PYTHONPATH=src python -m common.tokens keygen`, and pick a random `SERVICE_SECRET`. Set up the bucket with `python scripts/storage_setup.py`. That adds the lifecycle rule that removes frames nobody kept after 7 days. `python scripts/storage_setup.py policies` prints the access policies for the cell and global keys. The bucket also needs a CORS rule that allows `GET` from the web origin.

**Railway.** Use one project for the global layer and one project per cell, placed in the cell's region.
- The global project runs `docker/global.Dockerfile`, which holds account, leaderboard, matchmaking, the gateway and the web client. It also has Postgres, Redis and RabbitMQ.
- Each cell project runs `docker/cell.Dockerfile`, which holds a cell gateway, one lobby worker and one scanner worker. It also has its own Postgres and RabbitMQ, and LiveKit runs in the same region. Adding replicas adds one of each worker.

Set each app service's config-as-code path to `deploy/railway/global.toml` or `deploy/railway/cell.toml`. The variables are in `deploy/railway/global.env.example` and `deploy/railway/cell.env.example`. A new cell is a copy of the cell project. A cell takes its id and region from where it runs: the Railway service and its region, or the namespace and AWS region on EKS. It registers itself with its first heartbeat.

**EKS.** `deploy/helm/cell` installs one cell: lobby, cell gateway, and scanners scaled by KEDA on the `scan.jobs` backlog. Postgres, RabbitMQ and LiveKit run outside the chart, in the same region. Install it once per cell with that cell's values file.

**Draining a cell.** Set `CELL_DRAINING=1` (`cell.draining` in the chart). Matchmaking stops placing lobbies there. Once the cell's heartbeat shows no open lobbies, shut it down.

`./scripts/dev.sh` and `docker compose up` run one cell, `local`, next to the global layer, with one image per service.
