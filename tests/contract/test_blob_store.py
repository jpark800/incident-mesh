import pytest

from incimesh.core.ports import BlobStore


def test_blobs_round_trip(blob_store: BlobStore):
    large = bytes(range(256)) * 4096
    small_ref = blob_store.put(b"small")
    large_ref = blob_store.put(large)

    assert small_ref != large_ref
    assert blob_store.get(small_ref) == b"small"
    assert blob_store.get(large_ref) == large
    with pytest.raises(KeyError):
        blob_store.get("missing")
