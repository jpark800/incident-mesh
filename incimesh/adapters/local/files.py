"""A filesystem BlobStore: each blob is a file named by the SHA-256 of its content."""

import hashlib
import re
from pathlib import Path

REF = re.compile(r"[0-9a-f]{64}")


class FileBlobStore:
    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)

    def put(self, data: bytes) -> str:
        ref = hashlib.sha256(data).hexdigest()
        (self.root / ref).write_bytes(data)
        return ref

    def get(self, ref: str) -> bytes:
        path = self.root / ref
        if not REF.fullmatch(ref) or not path.is_file():
            raise KeyError(ref)
        return path.read_bytes()
