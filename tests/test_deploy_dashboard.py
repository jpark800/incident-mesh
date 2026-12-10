from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import boto3
import pytest
from moto import mock_aws

from incimesh.deploy.dashboard import IMMUTABLE, NO_CACHE, upload

BUCKET = "dashboard"
NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)


@pytest.fixture
def aws(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Any, Any, str]]:
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=BUCKET)
        cloudfront = boto3.client("cloudfront", region_name="us-east-1")
        distribution = cloudfront.create_distribution(
            DistributionConfig={
                "CallerReference": "test",
                "Comment": "",
                "Enabled": True,
                "Origins": {
                    "Quantity": 1,
                    "Items": [
                        {
                            "Id": "dashboard",
                            "DomainName": f"{BUCKET}.s3.amazonaws.com",
                            "S3OriginConfig": {"OriginAccessIdentity": ""},
                        }
                    ],
                },
                "DefaultCacheBehavior": {
                    "TargetOriginId": "dashboard",
                    "ViewerProtocolPolicy": "allow-all",
                },
            }
        )["Distribution"]["Id"]
        yield s3, cloudfront, distribution


def build(tmp: Path, name: str, assets: list[str]) -> Path:
    root = tmp / name
    (root / "assets").mkdir(parents=True)
    for asset in assets:
        (root / "assets" / asset).write_text(f"// {asset}")
    (root / "index.html").write_text(f"<title>{name}</title>")
    (root / "favicon.svg").write_text("<svg/>")
    return root


def objects(s3: Any, prefix: str = "") -> list[str]:
    found = s3.list_objects_v2(Bucket=BUCKET, Prefix=prefix).get("Contents", [])
    return sorted(item["Key"] for item in found)


def test_uploads_assets_first_and_index_last_with_their_caching(
    aws: tuple[Any, Any, str], tmp_path: Path
):
    s3, cloudfront, distribution = aws

    report = upload(s3, cloudfront, BUCKET, distribution, build(tmp_path, "v1", ["a.js"]), NOW)

    assert report.uploaded == ["assets/a.js", "favicon.svg", "index.html"]
    asset = s3.head_object(Bucket=BUCKET, Key="assets/a.js")
    page = s3.head_object(Bucket=BUCKET, Key="index.html")
    assert (asset["CacheControl"], asset["ContentType"]) == (IMMUTABLE, "text/javascript")
    assert (page["CacheControl"], page["ContentType"]) == (NO_CACHE, "text/html; charset=utf-8")
    [invalidation] = cloudfront.list_invalidations(DistributionId=distribution)["InvalidationList"][
        "Items"
    ]
    paths = cloudfront.get_invalidation(DistributionId=distribution, Id=invalidation["Id"])
    assert paths["Invalidation"]["InvalidationBatch"]["Paths"]["Items"] == [
        "/config.json",
        "/favicon.svg",
        "/index.html",
    ]


def test_keeps_the_replaced_builds_assets_for_a_day(aws: tuple[Any, Any, str], tmp_path: Path):
    s3, cloudfront, distribution = aws
    upload(s3, cloudfront, BUCKET, distribution, build(tmp_path, "v1", ["a.js", "shared.js"]), NOW)
    week = NOW + timedelta(days=7)

    second = upload(
        s3, cloudfront, BUCKET, distribution, build(tmp_path, "v2", ["b.js", "shared.js"]), week
    )

    assert second.uploaded == ["assets/b.js", "favicon.svg", "index.html"]
    assert second.kept == 1
    assert second.deleted == []
    assert objects(s3, "assets/") == ["assets/a.js", "assets/b.js", "assets/shared.js"]

    third = upload(
        s3,
        cloudfront,
        BUCKET,
        distribution,
        build(tmp_path, "v3", ["c.js"]),
        week + timedelta(hours=2),
    )

    # v1 was replaced only two hours ago, so its assets stay too.
    assert third.deleted == []
    assert objects(s3, "assets/") == [
        "assets/a.js",
        "assets/b.js",
        "assets/c.js",
        "assets/shared.js",
    ]

    upload(
        s3,
        cloudfront,
        BUCKET,
        distribution,
        build(tmp_path, "v4", ["c.js"]),
        week + timedelta(days=2),
    )

    assert objects(s3, "assets/") == ["assets/c.js"]
    assert len(objects(s3, "_deploys/")) == 2


def test_the_first_upload_keeps_the_build_already_there(aws: tuple[Any, Any, str], tmp_path: Path):
    s3, cloudfront, distribution = aws
    s3.put_object(Bucket=BUCKET, Key="assets/old.js", Body=b"// old")

    report = upload(s3, cloudfront, BUCKET, distribution, build(tmp_path, "v1", ["a.js"]), NOW)

    assert report.deleted == []
    assert objects(s3, "assets/") == ["assets/a.js", "assets/old.js"]
    later = upload(
        s3,
        cloudfront,
        BUCKET,
        distribution,
        build(tmp_path, "v2", ["a.js"]),
        NOW + timedelta(days=2),
    )
    assert later.deleted == ["assets/old.js"]


def test_refuses_a_build_without_its_page(aws: tuple[Any, Any, str], tmp_path: Path):
    s3, cloudfront, distribution = aws

    with pytest.raises(ValueError, match="no index.html"):
        upload(s3, cloudfront, BUCKET, distribution, tmp_path, NOW)
