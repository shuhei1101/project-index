"""content の確認の子プロセスのエントリーポイントの単体テスト。"""

from __future__ import annotations

import io
import json

from project_index.features.write.content_check_worker import check_stream


def test_check_stream() -> None:
    """入力の順に、誤りか null を出力する（正常系）。"""
    # 準備
    source = io.StringIO(json.dumps(["id: a\n", "id: [a\n", "- a\n"]))
    output = io.StringIO()
    # 実行
    check_stream(source, output)
    # 検証
    valid, broken, sequence = json.loads(output.getvalue())
    assert valid is None
    assert (broken["line"], broken["column"]) == (2, 1)
    assert sequence["reason"] == "最上位が辞書ではありません"
