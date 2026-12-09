"""Upload the dashboard's build so a page open during a deploy keeps working (#161, #171).

In order:

1. The files under `assets/`, whose names carry a hash of their content: each uploaded once, and
   cached for a year.
2. The other files, then `index.html` last, which names this build's assets: cached by no one.
3. A manifest of this build's assets, under `_deploys/`, named for when it was deployed.
4. CloudFront forgets its copies of the files outside `assets/` and of `config.json`, which the web
   stack writes.
5. Assets no build still needs are deleted. A build's assets stay until a day after the next deploy
   replaced it, so a page loaded before a deploy can still fetch the scripts it loads later.

    python -m incimesh.deploy.dashboard BUCKET DISTRIBUTION_ID [BUILD_DIR]
"""

import json
import sys
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import boto3

if TYPE_CHECKING:
    from types_boto3_cloudfront.client import CloudFrontClient
    from types_boto3_s3.client import S3Client

ASSETS = "assets/"
MANIFESTS = "_deploys/"
KEEP = timedelta(days=1)
"""How long a replaced build's assets stay."""
STAMP = "%Y%m%dT%H%M%S.%fZ"
IMMUTABLE = "public, max-age=31536000, immutable"
NO_CACHE = "no-cache"
CONTENT_TYPES = {
    "html": "text/html; charset=utf-8",
    "js": "text/javascript",
    "css": "text/css",
    "json": "application/json",
    "svg": "image/svg+xml",
    "png": "image/png",
    "ico": "image/x-icon",
    "woff2": "font/woff2",
    "txt": "text/plain; charset=utf-8",
    "map": "application/json",
}


@dataclass
class Report:
    uploaded: list[str] = field(default_factory=list[str])
    kept: int = 0
    """Assets already in the bucket, from an earlier build."""
    deleted: list[str] = field(default_factory=list[str])

    def summary(self) -> str:
        return (
            f"Uploaded {len(self.uploaded)} files, kept {self.kept} assets already there, "
            f"deleted {len(self.deleted)} assets no build needs."
        )


def content_type(key: str) -> str:
    return CONTENT_TYPES.get(key.rsplit(".", 1)[-1], "application/octet-stream")


def keys(s3: "S3Client", bucket: str, prefix: str) -> Iterator[str]:
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
        for item in page.get("Contents", []):
            if "Key" in item:
                yield item["Key"]


def manifest_key(at: datetime) -> str:
    return f"{MANIFESTS}{at.astimezone(UTC).strftime(STAMP)}.json"


def deployed_at(key: str) -> datetime:
    return datetime.strptime(key.removeprefix(MANIFESTS).removesuffix(".json"), STAMP).replace(
        tzinfo=UTC
    )


def put_manifest(s3: "S3Client", bucket: str, at: datetime, assets: Sequence[str]) -> str:
    key = manifest_key(at)
    s3.put_object(
        Bucket=bucket,
        Key=key,
        Body=json.dumps({"assets": sorted(assets)}).encode(),
        ContentType="application/json",
        CacheControl=NO_CACHE,
    )
    return key


def upload(
    s3: "S3Client",
    cloudfront: "CloudFrontClient",
    bucket: str,
    distribution: str,
    build: Path,
    now: datetime,
) -> Report:
    files = sorted(
        path.relative_to(build).as_posix() for path in build.rglob("*") if path.is_file()
    )
    if "index.html" not in files:
        raise ValueError(f"{build} has no index.html: build the dashboard first")
    assets = [name for name in files if name.startswith(ASSETS)]
    pages = [name for name in files if not name.startswith(ASSETS) and name != "index.html"]
    present = set(keys(s3, bucket, ASSETS))
    manifests = sorted(keys(s3, bucket, MANIFESTS))
    if not manifests and present:
        # The first deploy this way: the build already there counts as the one it replaces.
        manifests.append(put_manifest(s3, bucket, now - timedelta(seconds=1), sorted(present)))

    report = Report(kept=len(present.intersection(assets)))
    for name in [*(a for a in assets if a not in present), *pages, "index.html"]:
        s3.put_object(
            Bucket=bucket,
            Key=name,
            Body=(build / name).read_bytes(),
            ContentType=content_type(name),
            CacheControl=IMMUTABLE if name.startswith(ASSETS) else NO_CACHE,
        )
        report.uploaded.append(name)
    manifests.append(put_manifest(s3, bucket, now, assets))

    paths = sorted({f"/{name}" for name in [*pages, "index.html"]} | {"/config.json"})
    cloudfront.create_invalidation(
        DistributionId=distribution,
        InvalidationBatch={
            "Paths": {"Quantity": len(paths), "Items": paths},
            "CallerReference": now.isoformat(),
        },
    )

    needed = set(assets)
    for manifest, successor in zip(manifests, manifests[1:], strict=False):
        if deployed_at(successor) <= now - KEEP:
            s3.delete_object(Bucket=bucket, Key=manifest)
            continue
        body = s3.get_object(Bucket=bucket, Key=manifest)["Body"].read()
        needed.update(json.loads(body)["assets"])
    for name in sorted(present - needed):
        s3.delete_object(Bucket=bucket, Key=name)
        report.deleted.append(name)
    return report


def main(argv: Sequence[str]) -> int:
    if len(argv) not in (2, 3):
        print(__doc__, file=sys.stderr)
        return 2
    bucket, distribution, *rest = argv
    build = Path(rest[0] if rest else "dashboard/dist")
    report = upload(
        boto3.client("s3"),
        boto3.client("cloudfront"),
        bucket,
        distribution,
        build,
        datetime.now(UTC),
    )
    print(report.summary())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
