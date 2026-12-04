"""An S3 BlobStore: each blob is an object named by the SHA-256 of its content."""

import hashlib
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from types_boto3_s3.client import S3Client

REF = re.compile(r"[0-9a-f]{64}")


class S3BlobStore:
    def __init__(self, client: "S3Client", bucket: str, prefix: str = "blobs/"):
        self.client = client
        self.bucket = bucket
        self.prefix = prefix

    def put(self, data: bytes) -> str:
        ref = hashlib.sha256(data).hexdigest()
        self.client.put_object(Bucket=self.bucket, Key=self.prefix + ref, Body=data)
        return ref

    def get(self, ref: str) -> bytes:
        if not REF.fullmatch(ref):
            raise KeyError(ref)
        try:
            found = self.client.get_object(Bucket=self.bucket, Key=self.prefix + ref)
        except self.client.exceptions.NoSuchKey as error:
            raise KeyError(ref) from error
        return found["Body"].read()
