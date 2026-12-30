from itertools import chain
from pathlib import Path

import pytest

from project_index.features.write.text_files import load_text_files
from project_index.features.write.types import WriteRequest, WriteToolRequest
from project_index.shared.errors import InvalidArgumentError

# 作業場所の外部のファイルが持つ、ほかに無い文字列
OUTSIDE_TEXT = "outside-marker-7f3a"


@pytest.fixture
def workplace(tmp_path: Path) -> Path:
    """ファイルを持つ作業場所を作り、隣に外部のファイルを置く。"""
    folder = tmp_path / "work"
    (folder / "drafts").mkdir(parents=True)
    (folder / "body.md").write_text("# 本文\n", encoding="utf-8")
    (folder / "drafts" / "part.md").write_text("一部", encoding="utf-8")
    (folder / "latin1.txt").write_bytes(b"\xe9t\xe9")
    (tmp_path / "secret.txt").write_text(OUTSIDE_TEXT, encoding="utf-8")
    (folder / "link-out.txt").symlink_to(tmp_path / "secret.txt")
    (folder / "link-in.md").symlink_to(folder / "body.md")
    return folder


def test_load_text_files(workplace: Path) -> None:
    """全ての指定できる値で、ファイルの指定を内容の文字列に置き換える（正常系）。"""
    # 準備
    request = WriteToolRequest.model_validate(
        {
            "cwd": str(workplace),
            "operations": [
                {
                    "op": "create",
                    "kind": "notes",
                    "data": {"id": "n1", "@body": {"@file": "body.md"}, "count": 1},
                },
                {
                    "op": "update",
                    "id": "n2",
                    "expected_version": "v1",
                    "set": {"items": [{"text": {"@file": "drafts/part.md"}}, "そのまま"]},
                    "add_to": {"notes": [{"@file": str(workplace / "drafts" / "part.md")}]},
                    "remove_from": {"tags": ["a"]},
                    "unset": ["old"],
                    "text_edits": [
                        {"field": "@body", "old": "x", "new": {"@file": "./drafts/../body.md"}},
                        {"field": "name", "old": "y", "new": "z", "replace_all": True},
                    ],
                },
                {
                    "op": "replace",
                    "id": "n3",
                    "expected_version": "v2",
                    "content": {"@file": "body.md"},
                },
                {"op": "rename", "id": "n4", "expected_version": "v3", "new_id": "n5"},
            ],
        }
    )
    # 実行
    result = load_text_files(request)
    # 検証
    assert result == WriteRequest.model_validate(
        {
            "cwd": str(workplace),
            "operations": [
                {
                    "op": "create",
                    "kind": "notes",
                    "data": {"id": "n1", "@body": "# 本文\n", "count": 1},
                },
                {
                    "op": "update",
                    "id": "n2",
                    "expected_version": "v1",
                    "set": {"items": [{"text": "一部"}, "そのまま"]},
                    "add_to": {"notes": ["一部"]},
                    "remove_from": {"tags": ["a"]},
                    "unset": ["old"],
                    "text_edits": [
                        {"field": "@body", "old": "x", "new": "# 本文\n"},
                        {"field": "name", "old": "y", "new": "z", "replace_all": True},
                    ],
                },
                {"op": "replace", "id": "n3", "expected_version": "v2", "content": "# 本文\n"},
                {"op": "rename", "id": "n4", "expected_version": "v3", "new_id": "n5"},
            ],
        }
    )


def test_load_text_files_when_no_file() -> None:
    """ファイルの指定が無い要求は、作業場所が無くても、操作以外の引数を含めて同じ内容にする（正常系）。"""
    # 準備
    arguments = {
        "source": "sample",
        "worktree": "/w/x",
        "atomic": False,
        "dry_run": True,
        "session_id": "s",
        "agent_id": "a",
        "commit": {"message": "m", "branch": "develop"},
        "operations": [
            {"op": "replace", "id": "a", "expected_version": "v1", "data": {"id": "a"}},
            {"op": "update", "id": "b", "expected_version": "v1", "set": {"name": "n"}},
        ],
    }
    # 実行
    result = load_text_files(WriteToolRequest.model_validate(arguments))
    # 検証
    assert result == WriteRequest.model_validate(arguments)


@pytest.mark.parametrize(
    ("name", "content", "expected"),
    [
        pytest.param("crlf.txt", b"a\r\nb\rc\n\n", "a\r\nb\rc\n\n", id="newlines"),
        pytest.param("empty.txt", b"", "", id="empty"),
    ],
)
def test_load_text_files_when_text_kept(
    workplace: Path, name: str, content: bytes, expected: str
) -> None:
    """改行と末尾の改行を変換せず、空のファイルは空の文字列にする（正常系）。"""
    # 準備
    (workplace / name).write_bytes(content)
    request = WriteToolRequest.model_validate(
        {
            "cwd": str(workplace),
            "operations": [{"op": "create", "kind": "k", "data": {"text": {"@file": name}}}],
        }
    )
    # 実行
    result = load_text_files(request)
    # 検証
    assert result.operations[0].model_dump()["data"] == {"text": expected}


def test_load_text_files_when_links_inside(workplace: Path, tmp_path: Path) -> None:
    """作業場所がリンクでも、作業場所の配下を指すリンクのファイルを読み込む（正常系）。"""
    # 準備
    linked = tmp_path / "linked"
    linked.symlink_to(workplace)
    request = WriteToolRequest.model_validate(
        {
            "cwd": str(linked),
            "operations": [
                {"op": "create", "kind": "k", "data": {"text": {"@file": "link-in.md"}}}
            ],
        }
    )
    # 実行
    result = load_text_files(request)
    # 検証
    assert result.operations[0].model_dump()["data"] == {"text": "# 本文\n"}


@pytest.mark.parametrize(
    ("path", "rule"),
    [
        pytest.param("../secret.txt", "作業場所の外部", id="parent"),
        pytest.param("{tmp}/secret.txt", "作業場所の外部", id="absolute"),
        pytest.param("link-out.txt", "作業場所の外部", id="link"),
        pytest.param("../missing.txt", "作業場所の外部", id="missing_outside"),
        pytest.param("missing.txt", "ファイルがありません", id="missing"),
        pytest.param("~/body.md", "ファイルがありません", id="home"),
        pytest.param("a\0b", "ファイルがありません", id="null_character"),
        pytest.param("drafts", "通常のファイルではありません", id="folder"),
        pytest.param(".", "通常のファイルではありません", id="workplace"),
        pytest.param("latin1.txt", "UTF-8", id="encoding"),
    ],
)
def test_load_text_files_when_unreadable(
    workplace: Path, tmp_path: Path, path: str, rule: str
) -> None:
    """読み込めないファイルを、値のパスと原因を持つ違反にし、内容を含めない（異常系）。"""
    # 準備
    request = WriteToolRequest.model_validate(
        {
            "cwd": str(workplace),
            "operations": [
                {"op": "create", "kind": "k", "data": {"id": "a"}},
                {
                    "op": "update",
                    "id": "b",
                    "expected_version": "v1",
                    "set": {"@body": {"@file": path.replace("{tmp}", str(tmp_path))}},
                },
            ],
        }
    )
    # 実行・検証
    with pytest.raises(InvalidArgumentError, match="引数が正しくありません") as exc_info:
        load_text_files(request)
    violation = exc_info.value.violations[0]
    assert len(exc_info.value.violations) == 1
    assert violation.path == "operations[1].set.@body"
    assert rule in violation.rule
    assert violation.fix != ""
    assert OUTSIDE_TEXT not in repr(exc_info.value.violations)


def test_load_text_files_when_permission_denied(
    workplace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """読み取りの権限が無いファイルを違反にする（異常系）。"""
    # 準備
    request = WriteToolRequest.model_validate(
        {
            "cwd": str(workplace),
            "operations": [{"op": "create", "kind": "k", "data": {"text": {"@file": "body.md"}}}],
        }
    )

    def denied(_self: Path) -> bytes:
        raise PermissionError

    monkeypatch.setattr(Path, "read_bytes", denied)
    # 実行・検証
    with pytest.raises(InvalidArgumentError) as exc_info:
        load_text_files(request)
    assert exc_info.value.violations[0].path == "operations[0].data.text"
    assert "読み込めません" in exc_info.value.violations[0].rule


def test_load_text_files_when_many_violations(workplace: Path) -> None:
    """形式の誤りと読み込めないファイルの違反を、値の並びの順に全て返す（異常系）。"""
    # 準備
    request = WriteToolRequest.model_validate(
        {
            "cwd": str(workplace),
            "operations": [
                {
                    "op": "update",
                    "id": "a",
                    "expected_version": "v1",
                    "set": {
                        "extra": {"@file": "body.md", "other": 1},
                        "empty": {"@file": ""},
                        "number": {"@file": 3},
                        "items": [{"text": {"@file": "missing.txt"}}],
                    },
                    "add_to": {"notes": ["x", {"@file": "drafts"}]},
                    "remove_from": {"tags": [{"@file": "body.md"}]},
                    "text_edits": [{"field": "f", "old": "o", "new": {"@file": "latin1.txt"}}],
                },
                {
                    "op": "replace",
                    "id": "b",
                    "expected_version": "v1",
                    "content": {"@file": "missing.txt"},
                },
            ],
        }
    )
    # 実行・検証
    with pytest.raises(InvalidArgumentError) as exc_info:
        load_text_files(request)
    assert [violation.path for violation in exc_info.value.violations] == [
        "operations[0].set.extra",
        "operations[0].set.empty",
        "operations[0].set.number",
        "operations[0].set.items[0].text",
        "operations[0].add_to.notes[1]",
        "operations[0].remove_from.tags[0]",
        "operations[0].text_edits[0].new",
        "operations[1].content",
    ]


def test_load_text_files_when_maximum(workplace: Path) -> None:
    """大きさの合計が上限と同じなら読み込む（正常系）。"""
    # 準備
    (workplace / "ten.txt").write_text("0123456789", encoding="utf-8")
    request = WriteToolRequest.model_validate(
        {
            "cwd": str(workplace),
            "operations": [
                {
                    "op": "create",
                    "kind": "k",
                    "data": {"a": {"@file": "ten.txt"}, "b": {"@file": "ten.txt"}},
                }
            ],
        }
    )
    # 実行
    result = load_text_files(request, max_bytes=20)
    # 検証
    assert result.operations[0].model_dump()["data"] == {"a": "0123456789", "b": "0123456789"}


def test_load_text_files_when_many_files(workplace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """想定する最大の件数（操作 50 件 × 20 か所）を、1 件につき 1 回の読み込みで全て置き換える（正常系）。"""
    # 準備
    names = [[f"many-{index}-{key}.txt" for key in range(20)] for index in range(50)]
    for name in chain.from_iterable(names):
        (workplace / name).write_text(name, encoding="utf-8")
    request = WriteToolRequest.model_validate(
        {
            "cwd": str(workplace),
            "operations": [
                {"op": "create", "kind": "k", "data": {"items": [{"@file": name} for name in row]}}
                for row in names
            ],
        }
    )
    read: list[str] = []
    original = Path.read_bytes

    def recording(self: Path) -> bytes:
        read.append(self.name)
        return original(self)

    monkeypatch.setattr(Path, "read_bytes", recording)
    # 実行
    result = load_text_files(request)
    # 検証
    assert [operation.model_dump()["data"] for operation in result.operations] == [
        {"items": row} for row in names
    ]
    assert len(read) == 1000
    assert len(set(read)) == 1000


def test_load_text_files_when_too_large(workplace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """同じファイルの 2 回分を含む合計が上限を超えたら、内容を読み込まずに上限と合計を返す（異常系）。"""
    # 準備
    (workplace / "ten.txt").write_text("0123456789", encoding="utf-8")
    request = WriteToolRequest.model_validate(
        {
            "cwd": str(workplace),
            "operations": [
                {
                    "op": "create",
                    "kind": "k",
                    "data": {"a": {"@file": "ten.txt"}, "b": {"@file": "ten.txt"}},
                }
            ],
        }
    )
    read: list[Path] = []

    def recording(self: Path) -> bytes:
        read.append(self)
        return b""

    monkeypatch.setattr(Path, "read_bytes", recording)
    # 実行・検証
    with pytest.raises(InvalidArgumentError) as exc_info:
        load_text_files(request, max_bytes=19)
    assert [violation.path for violation in exc_info.value.violations] == [
        "operations[0].data.a",
        "operations[0].data.b",
    ]
    assert "19 バイト" in exc_info.value.violations[0].rule
    assert "20 バイト" in exc_info.value.violations[0].rule
    assert read == []


def test_load_text_files_when_no_workplace() -> None:
    """作業場所が無い要求のファイルの指定を違反にする（異常系）。"""
    # 準備
    request = WriteToolRequest.model_validate(
        {"operations": [{"op": "create", "kind": "k", "data": {"text": {"@file": "/etc/hosts"}}}]}
    )
    # 実行・検証
    with pytest.raises(InvalidArgumentError) as exc_info:
        load_text_files(request)
    assert exc_info.value.violations[0].path == "operations[0].data.text"
    assert "作業場所がありません" in exc_info.value.violations[0].rule


def test_load_text_files_when_operation_invalid(workplace: Path) -> None:
    """必須のキーが無い操作は、ファイルを読み込む前に違反にする（異常系）。"""
    # 準備
    request = WriteToolRequest.model_validate(
        {
            "cwd": str(workplace),
            "operations": [{"op": "replace", "id": "a", "content": {"@file": "missing.txt"}}],
        }
    )
    # 実行・検証
    with pytest.raises(InvalidArgumentError) as exc_info:
        load_text_files(request)
    assert [violation.path for violation in exc_info.value.violations] == [
        "operations[0].expected_version"
    ]
