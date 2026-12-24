from __future__ import annotations

import json
import sqlite3
from typing import TYPE_CHECKING

import pytest

from project_index.features.documents import sqlite_rows as sqlite_rows_module
from project_index.features.documents.cache_ledger import CacheLedger, document_weight
from project_index.features.documents.sqlite_rows import (
    SqliteRowCache,
    SqliteRows,
    file_signature,
    inspect_table,
    read_rows,
)
from project_index.features.sources.types import DocumentTable, SqliteColumn, SqliteTable
from project_index.shared import yaml_plain as yaml_plain_module

if TYPE_CHECKING:
    from pathlib import Path

    from project_index.features.documents.types import Document
    from project_index.shared.json_types import YamlObject


def _create_notes(
    path: Path, rows: list[tuple[str, str, str, str, str, str]], *, wal: bool = False
) -> None:
    """テスト用の表 notes を作り、行を入れる。"""
    conn = sqlite3.connect(path)
    if wal:
        conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        "CREATE TABLE notes (id TEXT, title TEXT, summary TEXT, tags TEXT, aliases TEXT, state TEXT)"
    )
    conn.executemany("INSERT INTO notes VALUES (?, ?, ?, ?, ?, ?)", rows)
    conn.commit()
    conn.close()


def _notes_table(**sqlite_overrides: object) -> DocumentTable:
    """表 notes を指す行を作る。"""
    columns = [
        SqliteColumn(name="id", description="ID"),
        SqliteColumn(name="title", description="タイトル"),
        SqliteColumn(name="summary", description="要約"),
        SqliteColumn(name="tags", type="json", description="タグ"),
        SqliteColumn(name="aliases", type="json", description="別名"),
        SqliteColumn(name="state", description="状態"),
    ]
    values: dict[str, object] = {"file": "data/notes.db", "table": "notes", "columns": columns}
    values.update(sqlite_overrides)
    return DocumentTable(
        id="notes_db",
        paths=[],
        schema_path=None,
        sqlite=SqliteTable(**values),  # pyright: ignore[reportArgumentType]
        metadata={"name": "title", "description": "summary"},
        alias_type="term",
    )


_N1 = ("n1", "ゲーム実況 1", "今日の目標 1", json.dumps(["game"]), json.dumps(["実況"]), "active")
_N2 = ("n2", "雑談 1", "今日の目標 2", json.dumps(["talk"]), json.dumps([]), "active")


def _ids(documents: list[Document]) -> list[str]:
    return [document.id for document in documents]


def test_file_signature_changes_with_wal(tmp_path: Path) -> None:
    """WAL への書き込みで署名が変わる（正常系）。"""
    # 準備
    db = tmp_path / "notes.db"
    _create_notes(db, [_N1], wal=True)
    writer = sqlite3.connect(db)
    writer.execute("PRAGMA wal_autocheckpoint=0")
    before = file_signature(db)
    # 実行
    writer.execute("INSERT INTO notes VALUES ('n3', 't', 's', '[]', '[]', 'active')")
    writer.commit()
    after = file_signature(db)
    writer.close()
    # 検証
    assert before is not None
    assert after is not None
    assert before != after


def test_file_signature_when_missing(tmp_path: Path) -> None:
    """ファイルが無ければ None（正常系）。"""
    # 準備
    db = tmp_path / "missing.db"
    # 実行
    result = file_signature(db)
    # 検証
    assert result is None


def test_file_signature_when_unreadable(tmp_path: Path) -> None:
    """参照できないファイルは None（正常系）。"""
    # 準備
    (tmp_path / "file").write_text("x", encoding="utf-8")
    # 実行
    result = file_signature(tmp_path / "file" / "notes.db")
    # 検証
    assert result is None


def test_read_rows(tmp_path: Path) -> None:
    """行を文書にし、共通のメタデータと json の列を読む（正常系）。"""
    # 準備
    (tmp_path / "data").mkdir()
    _create_notes(tmp_path / "data/notes.db", [_N2, _N1])
    table = _notes_table()
    # 実行
    result = read_rows(tmp_path, "sample", table)
    # 検証
    assert _ids(result.documents) == ["n1", "n2"]
    n1 = result.documents[0]
    assert n1.kind == "notes_db"
    assert n1.source_id == "sample"
    assert n1.path == "data/notes.db"
    assert n1.metadata["name"] == "ゲーム実況 1"
    assert n1.metadata["description"] == "今日の目標 1"
    assert n1.metadata["tags"] == ["game"]
    assert n1.metadata["aliases"] == ["実況"]
    assert n1.metadata["alias_type"] == "term"
    assert n1.data["tags"] == ["game"]
    assert result.omitted == 0
    assert result.warnings == []
    assert result.signature is not None


def test_read_rows_when_over_limit(tmp_path: Path) -> None:
    """上限を超えた分は配信せずに数える（正常系）。"""
    # 準備
    (tmp_path / "data").mkdir()
    _create_notes(
        tmp_path / "data/notes.db",
        [
            ("a", "b-title", "s", "[]", "[]", "active"),
            ("b", "c-title", "s", "[]", "[]", "active"),
            ("c", "a-title", "s", "[]", "[]", "active"),
            ("d", "z-title", "s", "[]", "[]", "closed"),
        ],
    )
    table = _notes_table(where="state != 'closed'", order_by="title DESC", limit=2)
    # 実行
    result = read_rows(tmp_path, "sample", table)
    # 検証
    assert _ids(result.documents) == ["b", "a"]
    assert result.omitted == 1


def test_read_rows_when_integer_id(tmp_path: Path) -> None:
    """整数の id の列を文字列の ID にする（正常系）。"""
    # 準備
    (tmp_path / "data").mkdir()
    conn = sqlite3.connect(tmp_path / "data/notes.db")
    conn.execute("CREATE TABLE notice (id INTEGER PRIMARY KEY, title TEXT)")
    conn.executemany("INSERT INTO notice VALUES (?, ?)", [(1, "a"), (2, "b")])
    conn.commit()
    conn.close()
    table = DocumentTable(
        id="notice",
        paths=[],
        schema_path=None,
        sqlite=SqliteTable(
            file="data/notes.db",
            table="notice",
            columns=[
                SqliteColumn(name="id", type="integer", description="ID"),
                SqliteColumn(name="title", description="タイトル"),
            ],
        ),
        metadata={"name": "title"},
    )
    # 実行
    result = read_rows(tmp_path, "sample", table)
    # 検証
    assert _ids(result.documents) == ["1", "2"]


def test_read_rows_when_duplicate_id(tmp_path: Path) -> None:
    """重なる ID は最初の行だけを残す（正常系）。"""
    # 準備
    (tmp_path / "data").mkdir()
    _create_notes(tmp_path / "data/notes.db", [_N1, ("n1", "別の行", "s", "[]", "[]", "active")])
    table = _notes_table()
    # 実行
    result = read_rows(tmp_path, "sample", table)
    # 検証
    assert _ids(result.documents) == ["n1"]
    assert result.documents[0].metadata["name"] == "ゲーム実況 1"
    assert len(result.warnings) == 1
    assert "n1" in result.warnings[0]


def test_read_rows_when_bad_json(tmp_path: Path) -> None:
    """JSON として読めない値は空にする（正常系）。"""
    # 準備
    (tmp_path / "data").mkdir()
    _create_notes(tmp_path / "data/notes.db", [("n1", "t", "s", "not json", "[]", "active")])
    table = _notes_table()
    # 実行
    result = read_rows(tmp_path, "sample", table)
    # 検証
    assert result.documents[0].data["tags"] is None
    assert len(result.warnings) == 1
    assert "n1" in result.warnings[0]
    assert "tags" in result.warnings[0]


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(None, id="missing"),
        pytest.param(b"not a sqlite file", id="not_sqlite"),
    ],
)
def test_read_rows_when_unopenable(tmp_path: Path, content: bytes | None) -> None:
    """開けないファイルは警告で返す（異常系）。"""
    # 準備
    (tmp_path / "data").mkdir()
    db = tmp_path / "data/notes.db"
    if content is not None:
        db.write_bytes(content)
    table = _notes_table()
    # 実行
    result = read_rows(tmp_path, "sample", table)
    # 検証
    assert result.documents == []
    assert len(result.warnings) == 1
    assert result.signature is None
    assert db.exists() is (content is not None)


def test_read_rows_read_only(tmp_path: Path) -> None:
    """書き込みの文を where に入れても書き込まない（正常系）。"""
    # 準備
    (tmp_path / "data").mkdir()
    db = tmp_path / "data/notes.db"
    _create_notes(db, [_N1, _N2])
    before = db.read_bytes()
    table = _notes_table(where="1=1; DELETE FROM notes")
    # 実行
    result = read_rows(tmp_path, "sample", table)
    # 検証
    assert result.documents == []
    assert len(result.warnings) == 1
    assert db.read_bytes() == before


def test_read_rows_when_typical_values(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """実データに近い値の行を、往復編集の書き出しを使用せずに文書にする（正常系）。"""
    # 準備
    (tmp_path / "data").mkdir()
    reviews = json.dumps([{"from": "reviewer", "quote": "必須: `a: b` を直す", "pr": 449}, {}])
    _create_notes(
        tmp_path / "data/notes.db",
        [
            (
                "n1",
                "見出し: 1",
                "1 行目\n\n- 2 行目 # 3\n",
                '["topic:pr", "1"]',
                reviews,
                "2026-12-24",
            ),
            ("n2", "it's: b", "1 行の本文", "[]", "[]", "2026-12-24T10:00:00+00:00"),
        ],
    )
    calls: list[object] = []

    def recording(doc: object) -> str:
        calls.append(doc)
        return ""

    monkeypatch.setattr(yaml_plain_module, "dump_roundtrip", recording)
    # 実行
    result = read_rows(tmp_path, "sample", _notes_table())
    # 検証
    assert _ids(result.documents) == ["n1", "n2"]
    assert calls == []


def test_rows_reuse_when_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """ファイルが変わらなければ読み直さない（正常系）。"""
    # 準備
    (tmp_path / "data").mkdir()
    _create_notes(tmp_path / "data/notes.db", [_N1])
    calls: list[str] = []
    original = sqlite_rows_module.read_rows

    def counting(
        source_root: Path,
        source_id: str,
        table: DocumentTable,
        previous: SqliteRows | None = None,
    ) -> SqliteRows:
        calls.append(table.id)
        return original(source_root, source_id, table, previous)

    monkeypatch.setattr(sqlite_rows_module, "read_rows", counting)
    cache = SqliteRowCache(CacheLedger())
    table = _notes_table()
    # 実行
    first = cache.rows(tmp_path, "sample", table)
    second = cache.rows(tmp_path, "sample", table)
    # 検証
    assert calls == ["notes_db"]
    assert _ids(first.documents) == ["n1"]
    assert _ids(second.documents) == ["n1"]


@pytest.mark.parametrize("wal", [pytest.param(False, id="rollback"), pytest.param(True, id="wal")])
def test_rows_reload_when_changed(tmp_path: Path, wal: bool) -> None:
    """行を書き換えた後は読み直す（正常系）。"""
    # 準備
    (tmp_path / "data").mkdir()
    db = tmp_path / "data/notes.db"
    _create_notes(db, [_N1], wal=wal)
    cache = SqliteRowCache(CacheLedger())
    table = _notes_table()
    first = cache.rows(tmp_path, "sample", table)
    writer = sqlite3.connect(db)
    writer.execute("UPDATE notes SET title = '書き換えた' WHERE id = 'n1'")
    writer.execute("INSERT INTO notes VALUES ('n3', 't3', 's3', '[]', '[]', 'active')")
    writer.commit()
    writer.close()
    # 実行
    second = cache.rows(tmp_path, "sample", table)
    # 検証
    assert _ids(second.documents) == ["n1", "n3"]
    assert second.documents[0].metadata["name"] == "書き換えた"
    assert second.documents[0].version != first.documents[0].version


def test_rows_reload_when_definition_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """署名が同じでも行の定義が違えば読み直す（正常系）。"""
    # 準備
    (tmp_path / "data").mkdir()
    _create_notes(tmp_path / "data/notes.db", [_N1, _N2])
    calls: list[str | None] = []
    original = sqlite_rows_module.read_rows

    def counting(
        source_root: Path,
        source_id: str,
        table: DocumentTable,
        previous: SqliteRows | None = None,
    ) -> SqliteRows:
        calls.append(table.sqlite.where if table.sqlite else None)
        return original(source_root, source_id, table, previous)

    monkeypatch.setattr(sqlite_rows_module, "read_rows", counting)
    cache = SqliteRowCache(CacheLedger())
    game = _notes_table(where="id = 'n1'")
    talk = _notes_table(where="id = 'n2'")
    # 実行
    results = [
        cache.rows(tmp_path, "sample", game),
        cache.rows(tmp_path, "sample", talk),
        cache.rows(tmp_path, "sample", game),
        cache.rows(tmp_path, "sample", talk),
    ]
    # 検証
    assert calls == ["id = 'n1'", "id = 'n2'"]
    assert [_ids(result.documents) for result in results] == [["n1"], ["n2"], ["n1"], ["n2"]]


def test_rows_when_other_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """配信元の ID が違えば別に読む（正常系）。"""
    # 準備
    (tmp_path / "data").mkdir()
    _create_notes(tmp_path / "data/notes.db", [_N1])
    calls: list[str] = []
    original = sqlite_rows_module.read_rows

    def counting(
        source_root: Path,
        source_id: str,
        table: DocumentTable,
        previous: SqliteRows | None = None,
    ) -> SqliteRows:
        calls.append(source_id)
        return original(source_root, source_id, table, previous)

    monkeypatch.setattr(sqlite_rows_module, "read_rows", counting)
    cache = SqliteRowCache(CacheLedger())
    table = _notes_table()
    # 実行
    cache.rows(tmp_path, "a", table)
    cache.rows(tmp_path, "b", table)
    # 検証
    assert calls == ["a", "b"]


def test_rows_when_file_appears(tmp_path: Path) -> None:
    """開けなかったファイルを配置した後は読む（正常系）。"""
    # 準備
    (tmp_path / "data").mkdir()
    cache = SqliteRowCache(CacheLedger())
    table = _notes_table()
    first = cache.rows(tmp_path, "sample", table)
    _create_notes(tmp_path / "data/notes.db", [_N1])
    # 実行
    second = cache.rows(tmp_path, "sample", table)
    # 検証
    assert first.documents == []
    assert len(first.warnings) == 1
    assert _ids(second.documents) == ["n1"]


def test_rows_when_reloaded_released(tmp_path: Path) -> None:
    """読み直した行の前の文書を台帳から解放する（正常系）。"""
    # 準備
    (tmp_path / "data").mkdir()
    db = tmp_path / "data/notes.db"
    _create_notes(db, [_N1])
    ledger = CacheLedger()
    cache = SqliteRowCache(ledger)
    table = _notes_table()
    cache.rows(tmp_path, "sample", table)
    writer = sqlite3.connect(db)
    writer.execute("UPDATE notes SET title = '長いタイトルに書き換えた' WHERE id = 'n1'")
    writer.commit()
    writer.close()
    # 実行
    second = cache.rows(tmp_path, "sample", table)
    # 検証
    assert ledger.total == document_weight(second.documents[0])


def _execute(db: Path, statement: str) -> None:
    """別の接続で 1 文を実行して書き込む。"""
    writer = sqlite3.connect(db)
    writer.execute(statement)
    writer.commit()
    writer.close()


def test_rows_when_one_row_changed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """値が変わっていない行の文書を再利用し、変わった行のみ作成する（正常系）。"""
    # 準備
    (tmp_path / "data").mkdir()
    db = tmp_path / "data/notes.db"
    _create_notes(db, [_N1, _N2])
    cache = SqliteRowCache(CacheLedger())
    table = _notes_table()
    first = cache.rows(tmp_path, "sample", table)
    _execute(db, "UPDATE notes SET title = '書き換えた' WHERE id = 'n1'")
    calls: list[object] = []
    original = sqlite_rows_module.dump_plain

    def recording(data: YamlObject) -> str:
        calls.append(data["id"])
        return original(data)

    monkeypatch.setattr(sqlite_rows_module, "dump_plain", recording)
    # 実行
    second = cache.rows(tmp_path, "sample", table)
    # 検証
    assert calls == ["n1"]
    assert second.documents[0].metadata["name"] == "書き換えた"
    assert second.documents[1] is first.documents[1]


_BAD = ("n3", "t3", "s3", "not json", "[]", "active")
_N4 = ("n4", "t4", "s4", "[]", "[]", "active")


@pytest.mark.parametrize(
    ("rows", "overrides", "statement"),
    [
        pytest.param(
            [_N1, _N2],
            {},
            "INSERT INTO notes VALUES ('n10', 't', 's', '[]', '[]', 'active')",
            id="insert_between",
        ),
        pytest.param([_N1, _N2, _N4], {}, "DELETE FROM notes WHERE id = 'n2'", id="delete_between"),
        pytest.param(
            [_N1, _N2, _N4],
            {"order_by": "title ASC"},
            "UPDATE notes SET title = 'zz' WHERE id = 'n4'",
            id="reorder",
        ),
        pytest.param(
            [_N1, _BAD, _N4], {}, "UPDATE notes SET title = 'x' WHERE id = 'n1'", id="bad_json"
        ),
        pytest.param(
            [_N1, _N2, _N2, _N4],
            {},
            "UPDATE notes SET title = 'x' WHERE id = 'n1'",
            id="duplicate_same_values",
        ),
        pytest.param(
            [_N1, _N2, ("n2", "別の行", "s", "[]", "[]", "active"), _N4],
            {},
            "UPDATE notes SET title = 'x' WHERE id = 'n1'",
            id="duplicate_other_values",
        ),
        pytest.param(
            [_N1, _N2],
            {"limit": 2},
            "INSERT INTO notes VALUES ('n10', 't', 's', '[]', '[]', 'active')",
            id="over_limit",
        ),
    ],
)
def test_rows_same_as_first_read(
    tmp_path: Path,
    rows: list[tuple[str, str, str, str, str, str]],
    overrides: dict[str, object],
    statement: str,
) -> None:
    """再利用した結果が、全ての行を作成した結果と一致する（正常系）。"""
    # 準備
    (tmp_path / "data").mkdir()
    db = tmp_path / "data/notes.db"
    _create_notes(db, rows)
    cache = SqliteRowCache(CacheLedger())
    table = _notes_table(**overrides)
    cache.rows(tmp_path, "sample", table)
    _execute(db, statement)
    # 実行
    result = cache.rows(tmp_path, "sample", table)
    # 検証
    expected = read_rows(tmp_path, "sample", table)
    assert result.documents == expected.documents
    assert result.omitted == expected.omitted
    assert result.warnings == expected.warnings


@pytest.mark.parametrize(
    "statement",
    [
        pytest.param("UPDATE notes SET title = '書き換えた' WHERE id = 'n1'", id="same_object"),
        pytest.param(
            "INSERT INTO notes VALUES ('n10', 't', 's', '[]', '[]', 'active')", id="index_replaced"
        ),
    ],
)
def test_rows_when_reused_released(tmp_path: Path, statement: str) -> None:
    """文書を再利用した後も、台帳の合計が今の文書の大きさと一致する（正常系）。"""
    # 準備
    (tmp_path / "data").mkdir()
    db = tmp_path / "data/notes.db"
    _create_notes(db, [_N1, _N2, _N4])
    ledger = CacheLedger()
    cache = SqliteRowCache(ledger)
    table = _notes_table()
    cache.rows(tmp_path, "sample", table)
    _execute(db, statement)
    # 実行
    second = cache.rows(tmp_path, "sample", table)
    # 検証
    assert ledger.total == sum(document_weight(document) for document in second.documents)


def test_rows_when_value_type_changed(tmp_path: Path) -> None:
    """等しい値でも型が変わった行は作成し直す（正常系）。"""
    # 準備
    (tmp_path / "data").mkdir()
    db = tmp_path / "data/notes.db"
    _execute(db, "CREATE TABLE scores (id TEXT, score)")
    _execute(db, "INSERT INTO scores VALUES ('n1', 1)")
    table = _notes_table(
        table="scores",
        columns=[
            SqliteColumn(name="id", description="ID"),
            SqliteColumn(name="score", description="点数"),
        ],
    )
    table = table.model_copy(update={"metadata": {}})
    cache = SqliteRowCache(CacheLedger())
    first = cache.rows(tmp_path, "sample", table)
    _execute(db, "UPDATE scores SET score = 1.0")
    # 実行
    second = cache.rows(tmp_path, "sample", table)
    # 検証
    assert first.documents[0].body == "id: n1\nscore: 1\n"
    assert second.documents[0].body == "id: n1\nscore: 1.0\n"
    assert second.documents[0].version != first.documents[0].version


def test_drop_unit(tmp_path: Path) -> None:
    """捨てた行は次の呼び出しで読み直す（正常系）。"""
    # 準備
    (tmp_path / "data").mkdir()
    _create_notes(tmp_path / "data/notes.db", [_N1])
    ledger = CacheLedger()
    cache = SqliteRowCache(ledger)
    table = _notes_table()
    first = cache.rows(tmp_path, "sample", table)
    last = ledger.last()
    assert last is not None
    # 実行
    freed = cache.drop_unit(last[0])
    total = ledger.total
    second = cache.rows(tmp_path, "sample", table)
    # 検証
    assert freed == document_weight(first.documents[0])
    assert total == 0
    assert second is not first
    assert second.documents == first.documents


def test_inspect_table_violations(tmp_path: Path) -> None:
    """ファイル・表・列の欠けを違反にする（異常系）。"""
    # 準備
    (tmp_path / "data").mkdir()
    _create_notes(tmp_path / "data/notes.db", [_N1])
    missing_file = _notes_table(file="data/missing.db")
    missing_table = _notes_table(table="memos")
    missing_column = DocumentTable(
        id="notes_db",
        paths=[],
        schema_path=None,
        sqlite=SqliteTable(
            file="data/notes.db",
            table="notes",
            columns=[
                SqliteColumn(name="id", description="ID"),
                SqliteColumn(name="title", description="タイトル"),
            ],
        ),
        metadata={"name": "heading"},
    )
    # 実行
    file_result = inspect_table(tmp_path, missing_file, 2)
    table_result = inspect_table(tmp_path, missing_table, 3)
    column_result = inspect_table(tmp_path, missing_column, 4)
    # 検証
    assert [v.path for v in file_result[0]] == ["documents[2].sqlite.file"]
    assert [v.path for v in table_result[0]] == ["documents[3].sqlite.table"]
    assert [v.path for v in column_result[0]] == ["documents[4].metadata.name"]


def test_inspect_table_warnings(tmp_path: Path) -> None:
    """上限を超えた行の数を警告にする（正常系）。"""
    # 準備
    (tmp_path / "data").mkdir()
    _create_notes(tmp_path / "data/notes.db", [_N1, _N2])
    table = _notes_table(limit=1)
    # 実行
    violations, warnings = inspect_table(tmp_path, table, 0)
    # 検証
    assert violations == []
    assert len(warnings) == 1
    assert warnings[0].path == "documents[0].sqlite.limit"
    assert "1" in warnings[0].rule


def _no_id_table() -> DocumentTable:
    """`metadata` に `id` を書かず、列 `id` を `columns[]` に持たない行を作る。"""
    return DocumentTable(
        id="notes_db",
        paths=[],
        schema_path=None,
        sqlite=SqliteTable(
            file="data/notes.db",
            table="notes",
            columns=[SqliteColumn(name="title", description="タイトル")],
        ),
        metadata={"name": "title"},
    )


def test_inspect_table_when_id_column_missing(tmp_path: Path) -> None:
    """id に対応する列が columns[] に無い行を違反にする（異常系）。"""
    # 準備
    (tmp_path / "data").mkdir()
    _create_notes(tmp_path / "data/notes.db", [_N1])
    table = _no_id_table()
    # 実行
    violations, warnings = inspect_table(tmp_path, table, 0)
    # 検証
    assert [v.path for v in violations] == ["documents[0].sqlite.columns"]
    assert "id" in violations[0].rule
    assert warnings == []


def test_read_rows_when_id_column_missing(tmp_path: Path) -> None:
    """id に対応する列が columns[] に無い行は、例外を送出せず警告で返す（異常系）。"""
    # 準備
    (tmp_path / "data").mkdir()
    _create_notes(tmp_path / "data/notes.db", [_N1])
    table = _no_id_table()
    # 実行
    result = read_rows(tmp_path, "sample", table)
    # 検証
    assert result.documents == []
    assert len(result.warnings) == 1
    assert "id" in result.warnings[0]


def test_rows_reload_when_written_while_reading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """読んでいる間に書き込まれた行は、次の呼び出しで読み直して返す（正常系）。"""
    # 準備
    (tmp_path / "data").mkdir()
    db = tmp_path / "data/notes.db"
    _create_notes(db, [_N1], wal=True)
    original = sqlite_rows_module._fetch

    def fetch_then_write(conn: sqlite3.Connection, sqlite: SqliteTable, id_column: str) -> object:
        result = original(conn, sqlite, id_column)
        writer = sqlite3.connect(db)
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("INSERT INTO notes VALUES ('n3', 't3', 's3', '[]', '[]', 'active')")
        writer.commit()
        writer.close()
        return result

    monkeypatch.setattr(sqlite_rows_module, "_fetch", fetch_then_write)
    cache = SqliteRowCache(CacheLedger())
    table = _notes_table()
    first = cache.rows(tmp_path, "sample", table)
    monkeypatch.setattr(sqlite_rows_module, "_fetch", original)
    # 実行
    second = cache.rows(tmp_path, "sample", table)
    # 検証
    assert _ids(first.documents) == ["n1"]
    assert _ids(second.documents) == ["n1", "n3"]
