from __future__ import annotations

from project_index.features.documents.parsed import ParsedFileKey, key_digest


def test_key_digest_when_boundary_moved() -> None:
    """値の境目が違う鍵は別の値にする（正常系）。"""
    # 準備
    first = ParsedFileKey(source_id="a", path="bc", content_sha="s", table_hash="t")
    second = ParsedFileKey(source_id="ab", path="c", content_sha="s", table_hash="t")
    # 実行
    digests = [key_digest(first), key_digest(second)]
    # 検証
    assert digests[0] != digests[1]
    assert [len(digest) for digest in digests] == [32, 32]
