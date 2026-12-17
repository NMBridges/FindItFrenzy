"""This cell's identity, and the calls that cross between a cell and the global layer.

Those calls are few and never on a round's hot path: lobby creation and credentials (global to
cell), and results, violations, closed lobbies and heartbeats (cell to global). Each one carries
a service token for its audience, and failures are retried by the caller's outbox.
"""

import os
import re
import urllib.request
from pathlib import Path

import httpx

from common import tokens

_IMDS = "http://169.254.169.254/latest"
_NAMESPACE_FILE = Path("/var/run/secrets/kubernetes.io/serviceaccount/namespace")


def _aws_region() -> str:
    region = os.environ.get("AWS_REGION", "").strip() or os.environ.get("AWS_DEFAULT_REGION", "").strip()
    if region:
        return region
    # Instance metadata answers a pod only when the node's metadata hop limit is at least 2.
    try:
        ask_token = urllib.request.Request(
            f"{_IMDS}/api/token", method="PUT", headers={"X-aws-ec2-metadata-token-ttl-seconds": "60"}
        )
        with urllib.request.urlopen(ask_token, timeout=1) as response:
            token = response.read().decode()
        ask_region = urllib.request.Request(
            f"{_IMDS}/meta-data/placement/region", headers={"X-aws-ec2-metadata-token": token}
        )
        with urllib.request.urlopen(ask_region, timeout=1) as response:
            return response.read().decode().strip()
    except OSError:
        return ""


def _identity() -> tuple[str, str]:
    """This cell's id and region, from the platform it runs on. Every replica of a cell agrees on both."""
    service_id = os.environ.get("RAILWAY_SERVICE_ID", "").strip()
    if service_id:
        # A Railway service keeps its id for life, so its name and id name the cell.
        name = re.sub(r"[^a-z0-9]+", "-", os.environ.get("RAILWAY_SERVICE_NAME", "").lower()).strip("-")
        return f"{name or 'cell'}-{service_id[:8]}", os.environ.get("RAILWAY_REPLICA_REGION", "").strip() or "local"
    if os.environ.get("KUBERNETES_SERVICE_HOST"):
        # The Helm chart installs one cell per namespace. Clusters in two regions may reuse a namespace.
        region = _aws_region()
        if not region:
            raise RuntimeError("cannot tell this cell's AWS region: set AWS_REGION or allow pods instance metadata")
        return f"{region}-{_NAMESPACE_FILE.read_text().strip()}", region
    return "local", "local"


CELL_ID, REGION = _identity()
print(f"CELL_ID: {CELL_ID}, REGION: {REGION}")
# Where browsers reach this cell's gateway. Empty means the same origin as the global API.
GATEWAY_URL = os.environ.get("CELL_GATEWAY_URL", "").strip().rstrip("/")
# Where the global layer reaches this cell's gateway.
INTERNAL_URL = os.environ.get("CELL_INTERNAL_URL", "http://127.0.0.1:8100").strip().rstrip("/")
GLOBAL_INTERNAL_URL = os.environ.get("GLOBAL_INTERNAL_URL", "http://127.0.0.1:8000").strip().rstrip("/")
print(f"GATEWAY_URL: {GATEWAY_URL}, INTERNAL_URL: {INTERNAL_URL}, GLOBAL_INTERNAL_URL: {GLOBAL_INTERNAL_URL}")
# Most open lobbies placement sends here. Set it from a load test of one cell.
LOBBY_CAP = int(os.environ.get("CELL_LOBBY_CAP", "500"))
# A draining cell gets no new lobbies and can be shut down once its last one closes.
DRAINING = os.environ.get("CELL_DRAINING", "0") == "1"
TIMEOUT = float(os.environ.get("INTERNAL_TIMEOUT", "10"))


class CallFailed(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(f"{status}: {detail}")
        self.status = status
        self.detail = detail

    @property
    def permanent(self) -> bool:
        """The other side refused the request itself, so sending it again cannot help."""
        return 400 <= self.status < 500 and self.status not in (401, 408, 429)


async def call(method: str, base_url: str, path: str, audience: str, issuer: str, body: dict | None = None) -> dict:
    headers = {"authorization": f"Bearer {tokens.service_token(audience, issuer)}"}
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            response = await client.request(method, f"{base_url}{path}", json=body, headers=headers)
    except httpx.HTTPError as exc:
        raise CallFailed(503, f"{method} {path}: {exc}") from exc
    if response.status_code >= 400:
        try:
            detail = response.json().get("detail") or response.text
        except ValueError:
            detail = response.text
        raise CallFailed(response.status_code, str(detail)[:300])
    return response.json() if response.content else {}


async def to_global(method: str, path: str, body: dict | None = None) -> dict:
    return await call(method, GLOBAL_INTERNAL_URL, path, tokens.GLOBAL, CELL_ID, body)


async def to_cell(internal_url: str, cell_id: str, method: str, path: str, body: dict | None = None) -> dict:
    return await call(method, internal_url.rstrip("/"), path, cell_id, tokens.GLOBAL, body)
