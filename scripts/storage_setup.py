"""Prepares the victory frame bucket. Safe to run again.

    python scripts/storage_setup.py            creates the bucket and its lifecycle rule
    python scripts/storage_setup.py policies   also prints the two access policies to create keys with

Uses the same STORAGE_* variables as the services, with credentials that may change bucket settings.

Cells only write: each cell's scanner gets keys limited to the policy printed as "cell", which can
put objects under victory/ and read them back to check a repeated upload, but cannot list, delete
or change anything else. The global API and the leaderboard get the "global" policy, which reads
and retags frames. Browsers fetch frames through presigned links, so the bucket also needs CORS
allowing GET from the web origin, set through the provider's console or `mc cors set`.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from minio.commonconfig import ENABLED, Filter, Tag  # noqa: E402
from minio.lifecycleconfig import Expiration, LifecycleConfig, Rule  # noqa: E402

from common.store import PREFIX, bucket, connect  # noqa: E402

PENDING_DAYS = 7


def lifecycle() -> LifecycleConfig:
    # Frames whose round never reached the global API stay pending and are removed after a week.
    return LifecycleConfig(
        [
            Rule(
                ENABLED,
                rule_filter=Filter(tag=Tag("state", "pending")),
                rule_id="expire-pending-victory",
                expiration=Expiration(days=PENDING_DAYS),
            )
        ]
    )


def policies(name: str) -> dict:
    objects = f"arn:aws:s3:::{name}/{PREFIX}*"
    return {
        "cell": {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Effect": "Allow",
                    "Action": ["s3:PutObject", "s3:PutObjectTagging", "s3:GetObject"],
                    "Resource": [objects],
                }
            ],
        },
        "global": {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Effect": "Allow",
                    "Action": ["s3:GetObject", "s3:GetObjectTagging", "s3:PutObjectTagging"],
                    "Resource": [objects, f"arn:aws:s3:::{name}/victory_frames/*", f"arn:aws:s3:::{name}/victory_outlines/*"],
                }
            ],
        },
    }


def main() -> None:
    store = connect(timeout=10)
    name = bucket()
    if not store.bucket_exists(name):
        store.make_bucket(name)
        print(f"created bucket {name}")
    store.set_bucket_lifecycle(name, lifecycle())
    print(f"pending frames in {name} expire after {PENDING_DAYS} days")
    if sys.argv[1:] == ["policies"]:
        for role, policy in policies(name).items():
            print(f"\n{role} policy:")
            print(json.dumps(policy, indent=2))


if __name__ == "__main__":
    main()
