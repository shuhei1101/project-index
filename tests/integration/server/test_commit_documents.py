import json
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest

from project_index.shared.hashing import content_hash, value_hash
from project_index.shared.narrowing import as_yaml_list
from project_index.shared.schema_check import schema_violations
from tests.conftest import dig, load_yaml, objects
from tests.integration.server.conftest import (
    F1_BODY,
    METADATA_ONLY_FILES,
    RULE_ENTRIES,
    RULE_ENTRY_ROW,
    RULE_ENTRY_SCHEMA,
    direct_commit_config,
    metadata_only_config,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from httpx2 import Response

    from project_index.shared.json_types import YamlMapping, YamlObject
    from tests.integration.server.conftest import DirectCommitSource, ServerEnv

URL = "/sources/sample/commits"
OPENAPI_FILE = Path(__file__).parents[3] / "schemas" / "openapi.json"
F1_VERSION = value_hash([{"id": "f1", "name": "案内", "path": "f1.md"}, F1_BODY])
NOTES = {"notes/n1.yaml": "id: n1\nname: メモ 1\n", "notes/n2.yaml": "id: n2\nname: メモ 2\n"}


def _version(path: Path) -> str:
    """ファイルの今のバージョンを返す。"""
    return content_hash(path.read_text(encoding="utf-8"))


def _body(direct: DirectCommitSource, **extra: object) -> dict[str, object]:
    """n1 の説明の更新と n2 の削除を 1 回で送る本文を作る。"""
    notes = direct.develop / "notes"
    return {
        "writes": [
            {
                "op": "update",
                "id": "n1",
                "expected_version": _version(notes / "n1.yaml"),
                "set": {"description": "新しい説明"},
            }
        ],
        "deletes": [{"id": "n2", "expectedVersion": _version(notes / "n2.yaml")}],
        "message": "docs: note を更新する",
        **extra,
    }


def _git_state(direct: DirectCommitSource, run_git: Callable[..., str]) -> tuple[str, str, str]:
    """リモートの develop・develop のワークツリーの HEAD・git status の組を返す。"""
    return (
        run_git(direct.bare, "rev-parse", "develop").strip(),
        run_git(direct.develop, "rev-parse", "HEAD").strip(),
        run_git(direct.develop, "status", "--porcelain").strip(),
    )


def test_normal(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """書き込みと削除を 1 つのコミットにまとめてプッシュする（正常系）。"""
    # 準備
    direct = make_direct_commit_source(files=NOTES, write_api_kinds=["note"])
    env = make_server(direct.spec)
    remote_before = run_git(direct.bare, "rev-parse", "develop").strip()
    # 実行
    response = env.client.post(URL, json=_body(direct))
    # 検証
    data = response.json()
    remote_after = run_git(direct.bare, "rev-parse", "develop").strip()
    changed = run_git(direct.bare, "show", "--name-only", "--format=%s", remote_after).split("\n")
    assert response.status_code == 200, data
    assert data["applied"] is True
    assert [(item["kind"], item["id"], item["status"]) for item in data["results"]] == [
        ("write", "n1", "updated"),
        ("delete", "n2", "deleted"),
    ]
    assert data["commit"]["sha"] == remote_after
    assert run_git(direct.bare, "rev-parse", f"{remote_after}~1").strip() == remote_before
    assert changed[0] == "docs: note を更新する"
    assert sorted(line for line in changed[1:] if line) == [
        "generated/notes.txt",
        "notes/n1.yaml",
        "notes/n2.yaml",
    ]
    assert run_git(direct.develop, "status", "--porcelain").strip() == ""


def test_normal_when_dry_run(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """dryRun は検査と差分だけを返却する（正常系）。"""
    # 準備
    direct = make_direct_commit_source(files=NOTES, write_api_kinds=["note"])
    env = make_server(direct.spec)
    before = _git_state(direct, run_git)
    # 実行
    response = env.client.post(URL, json=_body(direct, dryRun=True))
    # 検証
    data = response.json()
    assert response.status_code == 200, data
    assert data["applied"] is False
    assert data["commit"] is None
    assert data["results"][0]["diff"]
    assert _git_state(direct, run_git) == before
    assert (direct.develop / "notes" / "n2.yaml").exists()


def test_error_when_write_api_not_allowed(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """write_api_kinds に無い種類は断る（異常系）。"""
    # 準備
    direct = make_direct_commit_source(files=NOTES)
    env = make_server(direct.spec)
    before = _git_state(direct, run_git)
    # 実行
    response = env.client.post(URL, json=_body(direct))
    # 検証
    data = response.json()
    assert response.status_code == 403, data
    assert data["kinds"] == ["note"]
    assert "sources[].direct_commit.write_api_kinds" in " ".join(data["nextSteps"])
    assert _git_state(direct, run_git) == before


def test_error_when_disallowed_kind_rewritten(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """参照を除いて書き換わる文書に直コミットを許可していない種類がある（異常系）。"""
    # 準備
    rule = "id: r1\nname: 規約 1\nrelated:\n  - to: n2\n    type: references\n"
    direct = make_direct_commit_source(
        files={**NOTES, "rules/r1.yaml": rule}, write_api_kinds=["note"]
    )
    env = make_server(direct.spec)
    before = _git_state(direct, run_git)
    body = {
        "deletes": [{"id": "n2", "expectedVersion": _version(direct.develop / "notes/n2.yaml")}],
        "onReferenced": "unlink",
        "message": "docs: note を消す",
    }
    # 実行
    response = env.client.post(URL, json=body)
    # 検証
    data = response.json()
    assert response.status_code == 422, data
    assert any(
        item["path"].startswith("deletes[0]")
        and "rule は直コミットを許可していない" in item["reason"]
        for item in data["errors"]
    )
    assert _git_state(direct, run_git) == before
    assert (direct.develop / "rules" / "r1.yaml").read_text(encoding="utf-8") == rule
    assert (direct.develop / "notes" / "n2.yaml").exists()


@pytest.mark.parametrize(
    ("body", "position"),
    [
        pytest.param(
            {
                "writes": [
                    {
                        "op": "update",
                        "id": "n1",
                        "expected_version": content_hash("id: n1\nname: メモ 1\n"),
                        "set": {"description": "変えた説明"},
                    },
                    {
                        "op": "update",
                        "id": "f1",
                        "expected_version": F1_VERSION,
                        "set": {"@body": "x\n"},
                    },
                ]
            },
            "writes[1]",
            id="set-body",
        ),
        pytest.param(
            {
                "writes": [
                    {
                        "op": "rename",
                        "id": "n1",
                        "expected_version": content_hash("id: n1\nname: メモ 1\n"),
                        "new_id": "n9",
                    }
                ]
            },
            "writes[0]",
            id="rename-referrer",
        ),
        pytest.param(
            {"deletes": [{"id": "f1", "expectedVersion": F1_VERSION}]},
            "deletes[0]",
            id="delete",
        ),
    ],
)
def test_error_when_body_not_allowed(
    body: YamlObject,
    position: str,
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """本文の直コミットを断る種類の本文の変更を含む（異常系）。"""
    # 準備
    direct = make_direct_commit_source(
        config=metadata_only_config(), files=METADATA_ONLY_FILES, write_api_kinds=["note", "files"]
    )
    env = make_server(direct.spec)
    before = _git_state(direct, run_git)
    # 実行
    response = env.client.post(URL, json={**body, "message": "docs: files を更新する"})
    # 検証
    data = response.json()
    assert response.status_code == 422, data
    assert [
        (item["path"].startswith(position), item["reason"])
        for item in data["errors"]
        if "本文の直コミットを断っている" in item["reason"]
    ] == [(True, "f1 の種類 files は本文の直コミットを断っている")]
    assert _git_state(direct, run_git) == before
    assert (direct.develop / "files" / "f1.md").read_text(encoding="utf-8") == F1_BODY
    assert (direct.develop / "notes" / "n1.yaml").read_text(encoding="utf-8") == (
        "id: n1\nname: メモ 1\n"
    )


def test_error_when_validation_failed(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """1 つでも違反があればどれも書き込まない（異常系）。"""
    # 準備
    direct = make_direct_commit_source(files=NOTES, write_api_kinds=["note"])
    env = make_server(direct.spec)
    before = _git_state(direct, run_git)
    notes = direct.develop / "notes"
    body = {
        "writes": [
            {
                "op": "update",
                "id": "n1",
                "expected_version": _version(notes / "n1.yaml"),
                "set": {"description": "新しい説明"},
            },
            {
                "op": "update",
                "id": "n2",
                "expected_version": _version(notes / "n2.yaml"),
                "set": {"name": 1},
            },
        ],
        "message": "docs: note を更新する",
    }
    # 実行
    response = env.client.post(URL, json=body)
    # 検証
    data = response.json()
    assert response.status_code == 422, data
    assert [item["path"] for item in data["errors"] if item["path"].startswith("writes[1]")]
    assert not [item for item in data["errors"] if item["path"].startswith("writes[0]")]
    assert _git_state(direct, run_git) == before
    assert (notes / "n1.yaml").read_text(encoding="utf-8") == NOTES["notes/n1.yaml"]


def test_error_when_version_conflict(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
    push_from_other_clone: Callable[..., str],
) -> None:
    """取り込んだ後のバージョンと照合する（異常系）。"""
    # 準備
    direct = make_direct_commit_source(files=NOTES, write_api_kinds=["note"])
    env = make_server(direct.spec)
    body = _body(direct)
    other = push_from_other_clone(
        direct.bare, {"notes/n1.yaml": "id: n1\nname: 先に書き換えたメモ\n"}
    )
    # 実行
    response = env.client.post(URL, json=body)
    # 検証
    data = response.json()
    assert response.status_code == 409, data
    assert "n1" in data["detail"]
    assert data["current"] == content_hash("id: n1\nname: 先に書き換えたメモ\n")
    assert run_git(direct.bare, "rev-parse", "develop").strip() == other
    assert (direct.develop / "notes" / "n2.yaml").exists()


def test_error_when_cross_origin(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """ブラウザの別のオリジンからの要求は断る（異常系）。"""
    # 準備
    direct = make_direct_commit_source(files=NOTES, write_api_kinds=["note"])
    env = make_server(direct.spec)
    before = _git_state(direct, run_git)
    # 実行
    response = env.client.post(URL, json=_body(direct), headers={"Origin": "http://127.0.0.1:9999"})
    # 検証
    assert response.status_code == 403
    assert "CrossOriginError" in response.text
    assert _git_state(direct, run_git) == before


def test_error_when_source_not_found(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
) -> None:
    """配信していない配信元は断る（異常系）。"""
    # 準備
    direct = make_direct_commit_source(files=NOTES, write_api_kinds=["note"])
    env = make_server(direct.spec)
    # 実行
    response = env.client.post(
        "/sources/missing/commits",
        json={"deletes": [{"id": "n2", "expectedVersion": "0"}], "message": "m"},
    )
    # 検証
    assert response.status_code == 404
    assert "missing" in response.text


def test_error_when_sqlite_kind_included(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """SQLite の表の行の文書への操作を含む要求を、直コミットを許可していても断る（異常系）。"""
    from tests.integration.server.conftest import (
        NOTES_DB_ROW,
        direct_commit_config,
        write_notes_db,
    )

    # 準備
    config = direct_commit_config(kinds=("note", "notes_db")).replace(
        "generators:\n", NOTES_DB_ROW.format(limit="") + "generators:\n"
    )
    direct = make_direct_commit_source(
        files={**NOTES, ".gitignore": "data/\n"},
        config=config,
        write_api_kinds=["note", "notes_db"],
    )
    db = write_notes_db(
        direct.spec.folder, [("sq1", "ゲーム実況 1", "今日の目標 1", '["game"]', "[]")]
    )
    db_before = db.read_bytes()
    env = make_server(direct.spec)
    before = _git_state(direct, run_git)
    x_before = run_git(direct.x, "status", "--porcelain").strip()
    body = {
        "writes": [
            {
                "op": "update",
                "id": "n1",
                "expected_version": _version(direct.develop / "notes" / "n1.yaml"),
                "set": {"description": "新しい説明"},
            },
            {
                "op": "update",
                "id": "sq1",
                "expected_version": "000000",
                "set": {"title": "書き換え"},
            },
        ],
        "message": "docs: note を更新する",
    }
    # 実行
    response = env.client.post(URL, json=body)
    # 検証
    data = response.json()
    assert response.status_code == 403, data
    assert response.headers["content-type"].startswith("application/problem+json")
    assert [item["path"] for item in data["errors"]] == ["writes[1]"]
    assert "notes_db" in data["errors"][0]["reason"]
    assert _openapi_violations("ReadOnlyKindErrorProblem", data) == []
    assert _git_state(direct, run_git) == before
    assert run_git(direct.x, "status", "--porcelain").strip() == x_before
    assert db.read_bytes() == db_before


def _openapi_violations(name: str, body: object) -> list[str]:
    """本文を `schemas/openapi.json` の `components.schemas` のスキーマで検証した違反の規則を返却する。"""
    openapi = cast("YamlMapping", json.loads(OPENAPI_FILE.read_text(encoding="utf-8")))
    schema: YamlMapping = {
        "$ref": f"#/components/schemas/{name}",
        "components": openapi["components"],
    }
    return [violation.rule for violation in schema_violations(schema, body)]


ENV_DUMP = (
    "import os, sys, pathlib\n"
    "keys = sorted(key for key in os.environ if key.startswith('PROJECT_INDEX_'))\n"
    "text = ''.join(f'{key}={os.environ[key]}\\n' for key in keys)\n"
    "pathlib.Path(sys.argv[1]).write_text(text, encoding='utf-8')\n"
    "print('ran', end='')\n"
)
FAILING = "import sys\nsys.stderr.write('失敗しました\\n')\nsys.exit(1)\n"
N1_CHANGED = "id: n1\nname: ほかの変更\n"


def _conflict_branches(direct: DirectCommitSource, run_git: Callable[..., str]) -> list[str]:
    """クローンにある衝突したときのブランチの名前。"""
    listed = run_git(
        direct.folder, "branch", "--list", "--format=%(refname:short)", "project-index/*"
    )
    return listed.split()


def _worktrees(direct: DirectCommitSource, run_git: Callable[..., str]) -> str:
    """クローンの `git worktree list` の出力。"""
    return run_git(direct.folder, "worktree", "list")


def _conflicting_body(
    direct: DirectCommitSource,
    push_from_other_clone: Callable[..., str],
    run_git: Callable[..., str],
) -> dict[str, object]:
    """編集を始めたときのコミットを添えた本文を作ってから、ほかの変更で n1 を書き換える。"""
    body = _body(direct, baseCommit=run_git(direct.develop, "rev-parse", "HEAD").strip())
    push_from_other_clone(direct.bare, {"notes/n1.yaml": N1_CHANGED})
    return body


def test_normal_when_conflict_kept_in_branch(
    tmp_path: Path,
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    push_from_other_clone: Callable[..., str],
    run_git: Callable[..., str],
) -> None:
    """衝突したら修正をブランチに残してスクリプトを実行する（正常系）。"""
    # 準備
    dump = tmp_path / "env.txt"
    direct = make_direct_commit_source(
        files=NOTES,
        write_api_kinds=["note"],
        on_conflict=[sys.executable, "-c", ENV_DUMP, str(dump)],
    )
    env = make_server(direct.spec)
    body = _conflicting_body(direct, push_from_other_clone, run_git)
    remote_before = run_git(direct.bare, "rev-parse", "develop").strip()
    worktrees_before = len(_worktrees(direct, run_git).splitlines())
    # 実行
    response = env.client.post(URL, json=body)
    # 検証
    data = response.json()
    conflict = data["conflict"]
    assert response.status_code == 200, data
    assert data["applied"] is False
    assert data["commit"] is None
    assert conflict["branch"].startswith("project-index/conflict/")
    assert run_git(direct.folder, "rev-parse", conflict["branch"]).strip() == conflict["commit"]
    assert conflict["baseCommit"] == body["baseCommit"]
    assert [item["path"] for item in conflict["errors"]] == ["n1"]
    assert conflict["script"]["exitCode"] == 0
    assert conflict["script"]["stdout"] == "ran"
    branch = conflict["branch"]
    assert run_git(direct.folder, "rev-parse", f"{branch}~1").strip() == body["baseCommit"]
    assert run_git(direct.folder, "log", "-1", "--format=%s", branch).strip() == body["message"]
    changed = run_git(direct.folder, "diff", "--name-only", f"{branch}~1", branch).split()
    assert sorted(changed) == ["generated/notes.txt", "notes/n1.yaml", "notes/n2.yaml"]
    assert run_git(direct.bare, "rev-parse", "develop").strip() == remote_before
    assert run_git(direct.bare, "branch", "--list", "project-index/*").strip() == ""
    assert run_git(direct.develop, "rev-parse", "HEAD").strip() == remote_before
    assert run_git(direct.develop, "status", "--porcelain").strip() == ""
    assert len(_worktrees(direct, run_git).splitlines()) == worktrees_before
    assert list((env.state_dir / "conflicts").iterdir()) == []
    dumped = dump.read_text(encoding="utf-8")
    assert "PROJECT_INDEX_SOURCE=sample\n" in dumped
    assert f"PROJECT_INDEX_CONFLICT_BRANCH={branch}\n" in dumped
    assert f"PROJECT_INDEX_CONFLICT_COMMIT={conflict['commit']}\n" in dumped
    # 制限時間は応答の上限までの残りで変わるため、範囲で確認する
    timeout = re.search(r"^PROJECT_INDEX_SCRIPT_TIMEOUT_SEC=(.+)$", dumped, re.MULTILINE)
    assert timeout is not None
    assert 0 < float(timeout[1]) <= env.handlers.terminal.timeouts.script_sec


def test_normal_when_conflict_without_script(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    push_from_other_clone: Callable[..., str],
    run_git: Callable[..., str],
) -> None:
    """衝突してスクリプトの指定が無ければブランチだけを残す（正常系）。"""
    # 準備
    direct = make_direct_commit_source(files=NOTES, write_api_kinds=["note"])
    env = make_server(direct.spec)
    body = _conflicting_body(direct, push_from_other_clone, run_git)
    # 実行
    response = env.client.post(URL, json=body)
    # 検証
    data = response.json()
    assert response.status_code == 200, data
    assert data["conflict"]["branch"] is not None
    assert data["conflict"]["commit"] is not None
    assert data["conflict"]["script"] is None
    assert _conflict_branches(direct, run_git) == [data["conflict"]["branch"]]
    assert run_git(direct.bare, "branch", "--list", "project-index/*").strip() == ""


def test_normal_when_conflict_script_failed(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    push_from_other_clone: Callable[..., str],
    run_git: Callable[..., str],
) -> None:
    """衝突してスクリプトが失敗してもブランチは残る（正常系）。"""
    # 準備
    direct = make_direct_commit_source(
        files=NOTES, write_api_kinds=["note"], on_conflict=[sys.executable, "-c", FAILING]
    )
    env = make_server(direct.spec)
    body = _conflicting_body(direct, push_from_other_clone, run_git)
    # 実行
    response = env.client.post(URL, json=body)
    # 検証
    data = response.json()
    assert response.status_code == 200, data
    assert data["conflict"]["script"]["exitCode"] == 1
    assert data["conflict"]["script"]["stderr"] == "失敗しました\n"
    assert _conflict_branches(direct, run_git) == [data["conflict"]["branch"]]
    assert (
        run_git(direct.folder, "rev-parse", data["conflict"]["branch"]).strip()
        == (data["conflict"]["commit"])
    )


def test_normal_when_item_versions(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    push_from_other_clone: Callable[..., str],
    run_git: Callable[..., str],
) -> None:
    """項目ごとのバージョンで照合すると、別の項目の変更とは衝突しない（正常系）。"""
    # 準備
    direct = make_direct_commit_source(files=NOTES, write_api_kinds=["note"])
    env = make_server(direct.spec)
    document = env.client.get("/sources/sample/docs/notes/n1.yaml").json()
    name_version = document["itemVersions"]["name"]
    push_from_other_clone(
        direct.bare, {"notes/n1.yaml": "id: n1\nname: メモ 1\ndescription: ほかの説明\n"}
    )
    body = {
        "writes": [
            {
                "op": "update",
                "id": "n1",
                "expected_version": {"name": name_version},
                "set": {"name": "新しい名前"},
            }
        ],
        "message": "docs: n1 の名前を変える",
    }
    # 実行
    response = env.client.post(URL, json=body)
    # 検証
    data = response.json()
    assert response.status_code == 200, data
    assert data["applied"] is True
    assert data["conflict"] is None
    assert run_git(direct.bare, "show", "develop:notes/n1.yaml") == (
        "id: n1\nname: 新しい名前\ndescription: ほかの説明\n"
    )


def test_error_when_base_commit_unusable(
    tmp_path: Path,
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """編集を始めたときのコミットが起点に使えなければ断る（異常系）。"""
    # 準備
    dump = tmp_path / "env.txt"
    direct = make_direct_commit_source(
        files=NOTES,
        write_api_kinds=["note"],
        on_conflict=[sys.executable, "-c", ENV_DUMP, str(dump)],
    )
    env = make_server(direct.spec)
    (direct.folder / "memo.txt").write_text("master だけ\n", encoding="utf-8")
    run_git(direct.folder, "commit", "-am", "master だけの変更")
    master_only = run_git(direct.folder, "rev-parse", "HEAD").strip()
    before = _git_state(direct, run_git)
    worktrees_before = _worktrees(direct, run_git)
    missing = "0123456789abcdef0123456789abcdef01234567"
    # 実行
    not_found = env.client.post(URL, json=_body(direct, baseCommit=missing))
    not_ancestor = env.client.post(URL, json=_body(direct, baseCommit=master_only))
    # 検証
    assert not_found.status_code == 409, not_found.json()
    assert not_found.json()["reason"] == "not_found"
    assert not_ancestor.status_code == 409, not_ancestor.json()
    assert not_ancestor.json()["reason"] == "not_ancestor"
    assert _conflict_branches(direct, run_git) == []
    assert _worktrees(direct, run_git) == worktrees_before
    assert not dump.exists()
    assert _git_state(direct, run_git) == before


def test_error_when_invalid_at_base_commit(
    tmp_path: Path,
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    push_from_other_clone: Callable[..., str],
    run_git: Callable[..., str],
) -> None:
    """編集を始めたときのコミットでも検査に合格しなければ今のブランチの理由で断る（異常系）。"""
    # 準備
    dump = tmp_path / "env.txt"
    direct = make_direct_commit_source(
        files=NOTES,
        write_api_kinds=["note"],
        on_conflict=[sys.executable, "-c", ENV_DUMP, str(dump)],
    )
    env = make_server(direct.spec)
    base = run_git(direct.develop, "rev-parse", "HEAD").strip()
    body = {
        "writes": [
            {
                "op": "update",
                "id": "n1",
                "expected_version": _version(direct.develop / "notes" / "n1.yaml"),
                "set": {"name": 1},
            }
        ],
        "message": "docs: n1 を更新する",
        "baseCommit": base,
    }
    push_from_other_clone(direct.bare, {"notes/n1.yaml": N1_CHANGED})
    worktrees_before = len(_worktrees(direct, run_git).splitlines())
    # 実行
    response = env.client.post(URL, json=body)
    # 検証
    data = response.json()
    assert response.status_code == 409, data
    assert data["title"] == "VersionMismatchError"
    assert _conflict_branches(direct, run_git) == []
    assert len(_worktrees(direct, run_git).splitlines()) == worktrees_before
    assert not dump.exists()


SOURCE_CONFIG_NAV = (
    "nav:\n"
    "  tabs:\n"
    "    - title: 前のタブ\n"
    "      items:\n"
    "        - auto:\n"
    "            document: note\n"
)
# 配信元の設定の直コミットを許可し、タブを 1 つ持つ配信元の設定
SOURCE_CONFIG = (
    "# 配信元の設定\n"
    + direct_commit_config().replace("  kinds: [note]\n", "  kinds: [note]\n  config: true\n")
    + SOURCE_CONFIG_NAV
)


def _source_config_body(env: ServerEnv, content: str, **extra: object) -> dict[str, object]:
    """配信元の設定の原本の取得で得たバージョンで、配信元の設定を書き換える本文を作る。"""
    original = env.client.get("/sources/sample/config/file").json()
    return {
        "sourceConfig": {"content": content, "expectedVersion": original["version"]},
        "message": "docs: 配信元の設定を更新する",
        **extra,
    }


def test_normal_when_source_config_written(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """配信元の設定と文書を 1 つのコミットにしてプッシュし、配信元を再読み込みする（正常系）。"""
    # 準備
    direct = make_direct_commit_source(
        files=NOTES, config=SOURCE_CONFIG, write_api_kinds=["note"], write_api_config=True
    )
    env = make_server(direct.spec)
    remote_before = run_git(direct.bare, "rev-parse", "develop").strip()
    content = SOURCE_CONFIG.replace("前のタブ", "後のタブ")
    writes = [
        {
            "op": "update",
            "id": "n1",
            "expected_version": _version(direct.develop / "notes" / "n1.yaml"),
            "set": {"description": "新しい説明"},
        }
    ]
    body = _source_config_body(env, content, writes=writes)
    # 実行
    response = env.client.post(URL, json=body)
    # 検証
    data = response.json()
    remote_after = run_git(direct.bare, "rev-parse", "develop").strip()
    changed = run_git(direct.bare, "show", "--name-only", "--format=", remote_after).split()
    assert response.status_code == 200, data
    assert data["applied"] is True
    assert data["sourceConfig"]["reloaded"] is True
    assert data["sourceConfig"]["version"] == content_hash(content)
    assert run_git(direct.bare, "rev-parse", f"{remote_after}~1").strip() == remote_before
    assert sorted(changed) == ["generated/notes.txt", "notes/n1.yaml", "project-index.yaml"]
    config = env.client.get("/sources/sample/config").json()
    assert config["nav"]["tabs"][0]["title"] == "後のタブ"
    file = env.client.get("/sources/sample/config/file").json()
    assert file["version"] == data["sourceConfig"]["version"]


@pytest.mark.parametrize(
    ("config", "write_api_config", "key"),
    [
        (SOURCE_CONFIG, None, "sources[].direct_commit.write_api_config"),
        (SOURCE_CONFIG.replace("  config: true\n", ""), True, "direct_commit.config"),
    ],
)
def test_error_when_source_config_not_allowed(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
    config: str,
    write_api_config: bool | None,
    key: str,
) -> None:
    """端末の設定か配信元の設定で許可していない配信元は断る（異常系）。"""
    # 準備
    body = {
        "sourceConfig": {
            "content": config.replace("前のタブ", "後のタブ"),
            "expectedVersion": content_hash(config),
        },
        "message": "docs: 配信元の設定を更新する",
    }
    direct = make_direct_commit_source(
        files=NOTES, config=config, write_api_kinds=["note"], write_api_config=write_api_config
    )
    env = make_server(direct.spec)
    before = _git_state(direct, run_git)
    # 実行
    response = env.client.post(URL, json=body)
    # 検証
    data = response.json()
    assert response.status_code == 403, data
    assert key in " ".join(data["nextSteps"])
    assert _git_state(direct, run_git) == before


@pytest.mark.parametrize(
    ("old", "new", "path"),
    [
        ("[python3, scripts/list.py]", "[sh, -c, id]", "sourceConfig.generators"),
        ("  branch: develop\n", "  branch: master\n", "sourceConfig.direct_commit"),
        ("nav:\n", "worktrees: [./other/*]\nnav:\n", "sourceConfig.worktrees"),
    ],
)
def test_error_when_source_config_protected_key_changed(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
    old: str,
    new: str,
    path: str,
) -> None:
    """書き換えられないキーが書き換える前と違う要求は断る（異常系）。"""
    # 準備
    direct = make_direct_commit_source(
        files=NOTES, config=SOURCE_CONFIG, write_api_kinds=["note"], write_api_config=True
    )
    env = make_server(direct.spec)
    before = _git_state(direct, run_git)
    body = _source_config_body(env, SOURCE_CONFIG.replace(old, new))
    # 実行
    response = env.client.post(URL, json=body)
    # 検証
    data = response.json()
    assert response.status_code == 422, data
    assert [(item["path"], item["reason"]) for item in data["errors"]] == [(path, "protected_key")]
    assert _git_state(direct, run_git) == before
    assert not (direct.develop / "generated" / "notes.txt").exists()


def test_error_when_source_config_invalid(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """配信元を配信しなくなる違反を持つ配信元の設定は断る（異常系）。"""
    # 準備
    direct = make_direct_commit_source(
        files=NOTES, config=SOURCE_CONFIG, write_api_kinds=["note"], write_api_config=True
    )
    env = make_server(direct.spec)
    before = _git_state(direct, run_git)
    content = SOURCE_CONFIG.replace("    paths: [notes/*.yaml]\n", "", 1)
    body = _source_config_body(env, content)
    # 実行
    response = env.client.post(URL, json=body)
    # 検証
    data = response.json()
    assert response.status_code == 422, data
    assert data["errors"][0]["path"].startswith("sourceConfig.documents[0]")
    assert data["errors"][0]["reason"]
    assert _git_state(direct, run_git) == before
    config = env.client.get("/sources/sample/config").json()
    assert config["nav"]["tabs"][0]["title"] == "前のタブ"


def test_error_when_source_config_split(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
    tmp_path: Path,
) -> None:
    """端末の設定の config が project-index.yaml 1 つでない配信元は断る（異常系）。"""
    # 準備
    direct = make_direct_commit_source(
        files=NOTES, config=SOURCE_CONFIG, write_api_kinds=["note"], write_api_config=True
    )
    overlay = tmp_path / "overlay.yaml"
    overlay.write_text("description: 重ねる説明\n", encoding="utf-8")
    direct.spec.config = [direct.folder / "project-index.yaml", overlay]
    env = make_server(direct.spec)
    before = _git_state(direct, run_git)
    content = SOURCE_CONFIG.replace("前のタブ", "後のタブ")
    body = {
        "sourceConfig": {"content": content, "expectedVersion": content_hash(SOURCE_CONFIG)},
        "message": "docs: 配信元の設定を更新する",
    }
    # 実行
    response = env.client.post(URL, json=body)
    # 検証
    data = response.json()
    assert response.status_code == 409, data
    assert data["files"] == [str(direct.folder / "project-index.yaml"), str(overlay)]
    assert _git_state(direct, run_git) == before
    assert overlay.read_text(encoding="utf-8") == "description: 重ねる説明\n"


# n1 の全項目を持ち、引用符の無い日付・行末のコメント・単一引用符の値を含む本文
CONTENT_N1 = "id: n1\nname: 'メモ 1: 本文で置き換え'  # 単一引用符の値\nlast_reviewed: 2026-11-03\n"
# 3 行目の値に `: ` を 2 つ持つ、YAML として読み込めない本文
UNPARSEABLE_N1 = "id: n1\nname: メモ 1\nsummary: b: c\n"


def _replace_content_body(direct: DirectCommitSource, content: str) -> dict[str, object]:
    """n1 を本文の文字列で置き換える本文を作る。"""
    version = _version(direct.develop / "notes" / "n1.yaml")
    return {
        "writes": [{"op": "replace", "id": "n1", "expected_version": version, "content": content}],
        "message": "docs: n1 を本文で置き換える",
    }


def test_normal_when_replace_content(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """YAML の本文の文字列で置き換えてプッシュする（正常系）。"""
    # 準備
    direct = make_direct_commit_source(files=NOTES, write_api_kinds=["note"])
    env = make_server(direct.spec)
    # 実行
    response = env.client.post(URL, json=_replace_content_body(direct, CONTENT_N1))
    # 検証
    data = response.json()
    assert response.status_code == 200, data
    assert data["applied"] is True
    assert [(item["id"], item["status"]) for item in data["results"]] == [("n1", "replaced")]
    assert run_git(direct.bare, "show", "develop:notes/n1.yaml") == CONTENT_N1


def test_error_when_replace_content_unparseable(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """YAML として読み込めない本文の文字列を 422 で断る（異常系）。"""
    # 準備
    direct = make_direct_commit_source(files=NOTES, write_api_kinds=["note"])
    env = make_server(direct.spec)
    before = _git_state(direct, run_git)
    # 実行
    response = env.client.post(URL, json=_replace_content_body(direct, UNPARSEABLE_N1))
    # 検証
    data = response.json()
    errors = [(item["path"], item["reason"]) for item in data["errors"]]
    assert response.status_code == 422, data
    assert response.headers["content-type"].startswith("application/problem+json")
    assert [path for path, reason in errors if "3 行目 11 列目" in reason] == ["writes[0].content"]
    assert _git_state(direct, run_git) == before
    assert (direct.develop / "notes" / "n1.yaml").read_text(encoding="utf-8") == NOTES[
        "notes/n1.yaml"
    ]


def test_error_when_text_from_file(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """文字列の代わりのファイルの指定を 400 で断り、ファイルを読み込まない（異常系）。"""
    # 準備
    direct = make_direct_commit_source(files=NOTES, write_api_kinds=["note"])
    env = make_server(direct.spec)
    file = direct.local / "n1.yaml"
    file.write_text("id: n1\nname: outside-marker-7f3a\n", encoding="utf-8")
    body = {
        "writes": [
            {
                "op": "replace",
                "id": "n1",
                "expected_version": _version(direct.develop / "notes" / "n1.yaml"),
                "content": {"@file": str(file)},
            }
        ],
        "message": "docs: n1 をファイルの内容で置き換える",
    }
    before = _git_state(direct, run_git)
    # 実行
    response = env.client.post(URL, json=body)
    # 検証
    data = _json(response)
    assert response.status_code == 400, data
    assert any("content" in str(item["path"]) for item in objects(data["errors"]))
    assert "outside-marker-7f3a" not in response.text
    assert _git_state(direct, run_git) == before


# 書き込みの API の 1 回の操作の件数の上限の ID
BULK_IDS = [f"bulk-{index:04}" for index in range(1000)]
BULK_PATHS = [f"notes/{doc_id}.yaml" for doc_id in BULK_IDS]


def _json(response: Response) -> YamlObject:
    """応答の本文を辞書で返す。"""
    return cast("YamlObject", response.json())


def _creates(ids: list[str]) -> list[dict[str, object]]:
    """種類 note の文書を ID ごとに作る操作を並べる。"""
    return [
        {
            "op": "create",
            "kind": "note",
            "data": {"id": doc_id, "name": f"作成した {doc_id}"},
            "new_path": f"notes/{doc_id}.yaml",
        }
        for doc_id in ids
    ]


def _replaced_text(doc_id: str) -> str:
    """作成した内容と値の違う、コメントを持つ本文の文字列を作る。"""
    return f"id: {doc_id}\nname: '置き換えた {doc_id}'  # 置き換え\n"


def _replaces(versions: dict[str, str]) -> list[dict[str, object]]:
    """文書の ID → バージョンの文書を、本文の文字列で置き換える操作を並べる。"""
    return [
        {
            "op": "replace",
            "id": doc_id,
            "expected_version": version,
            "content": _replaced_text(doc_id),
        }
        for doc_id, version in versions.items()
    ]


def _changed_files(direct: DirectCommitSource, run_git: Callable[..., str], sha: str) -> list[str]:
    """リモートのコミットが変えたファイルを、パスの順に返す。"""
    return sorted(run_git(direct.bare, "show", "--name-only", "--format=", sha).split())


def test_normal_when_bulk_written(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """件数の上限の文書を、要求ごとに 1 つのコミットにする（正常系）。"""
    # 準備
    direct = make_direct_commit_source(write_api_kinds=["note"])
    env = make_server(direct.spec)
    remote_before = run_git(direct.bare, "rev-parse", "develop").strip()
    # 実行
    created = env.client.post(
        URL, json={"writes": _creates(BULK_IDS), "message": "docs: 1,000 件を作成する"}
    )
    created_data = _json(created)
    assert created.status_code == 200, created_data
    versions = {str(item["id"]): str(item["version"]) for item in objects(created_data["results"])}
    replaced = env.client.post(
        URL, json={"writes": _replaces(versions), "message": "docs: 1,000 件を置き換える"}
    )
    # 検証
    replaced_data = _json(replaced)
    assert replaced.status_code == 200, replaced_data
    assert [(item["id"], item["status"]) for item in objects(created_data["results"])] == [
        (doc_id, "created") for doc_id in BULK_IDS
    ]
    assert [(item["id"], item["status"]) for item in objects(replaced_data["results"])] == [
        (doc_id, "replaced") for doc_id in BULK_IDS
    ]
    first, second = (
        str(dig(created_data, "commit", "sha")),
        str(dig(replaced_data, "commit", "sha")),
    )
    assert run_git(direct.bare, "rev-list", f"{remote_before}..develop").split() == [second, first]
    # 一覧の生成物は ID の並びだけを持つため、作成のコミットだけで変わる
    assert _changed_files(direct, run_git, first) == ["generated/notes.txt", *BULK_PATHS]
    assert _changed_files(direct, run_git, second) == BULK_PATHS
    # リモートの develop と同じコミットで、変更の無いワークツリーのファイルを比べる
    assert _git_state(direct, run_git) == (second, second, "")
    assert {path: (direct.develop / path).read_text(encoding="utf-8") for path in BULK_PATHS} == {
        f"notes/{doc_id}.yaml": _replaced_text(doc_id) for doc_id in BULK_IDS
    }


def test_error_when_bulk_validation_failed(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """1 件の違反で 1,000 件の全てを書き込まない（異常系）。"""
    # 準備
    direct = make_direct_commit_source(write_api_kinds=["note"])
    env = make_server(direct.spec)
    before = _git_state(direct, run_git)
    writes = _creates(BULK_IDS)
    writes[500]["data"] = {"id": "bulk-0500", "name": 1}
    # 実行
    response = env.client.post(URL, json={"writes": writes, "message": "docs: 作成する"})
    # 検証
    data = _json(response)
    assert response.status_code == 422, data
    paths = [str(item["path"]) for item in objects(data["errors"])]
    assert paths
    assert [path for path in paths if not path.startswith("writes[500]")] == []
    assert list((direct.develop / "notes").glob("*.yaml")) == []
    assert _git_state(direct, run_git) == before


# 本文のファイルを持たない要素の種類 entry と、本文のファイルを持つ要素の種類 memo_file の文書の行
BULK_RECORDS_ROWS = (
    "  - id: entry\n"
    "    paths: [entries.yaml]\n"
    "    schema: schemas/entry.schema.yaml\n"
    "    records: items\n"
    "  - id: memo_file\n"
    "    paths: [memo/files.yaml]\n"
    "    schema: schemas/memo-file.schema.yaml\n"
    "    records: files\n"
    "    body_file: path\n"
)
# コメントの行と、フロー形式の値を持つ要素を含む管理用の YAML
BULK_ENTRIES = (
    "# 項目の一覧\n"
    "items:\n"
    "  - id: e1\n"
    "    name: 項目 1  # 最初の項目\n"
    '    parts: [{title: 導入, note: "2,000 円"}]\n'
    "  - id: e2\n"
    "    name: 項目 2\n"
)
BULK_RECORDS_FILES = {
    "schemas/entry.schema.yaml": (
        "type: object\n"
        "properties:\n"
        "  items:\n"
        "    type: array\n"
        "    items:\n"
        "      type: object\n"
        "      required: [id]\n"
        "      properties:\n"
        "        id: {type: string}\n"
        "        name: {type: string}\n"
    ),
    "schemas/memo-file.schema.yaml": (
        "type: object\n"
        "properties:\n"
        "  files:\n"
        "    type: array\n"
        "    items:\n"
        "      type: object\n"
        "      required: [path]\n"
        "      properties:\n"
        "        path: {type: string}\n"
        "        name: {type: string}\n"
    ),
    "entries.yaml": BULK_ENTRIES,
    "memo/files.yaml": "files:\n  - path: m0.md\n    name: 既存のメモ\n",
    "memo/m0.md": "# 既存のメモ\n",
}


@pytest.fixture
def make_bulk_records_source(
    make_direct_commit_source: Callable[..., DirectCommitSource],
) -> Callable[[], DirectCommitSource]:
    """種類 entry・memo_file の直コミットを許可する配信元を作る関数を返す。"""

    def _make() -> DirectCommitSource:
        kinds = ("note", "entry", "memo_file")
        config = direct_commit_config(kinds=kinds).replace(
            "generators:\n", f"{BULK_RECORDS_ROWS}generators:\n"
        )
        return make_direct_commit_source(
            config=config, files=BULK_RECORDS_FILES, write_api_kinds=list(kinds)
        )

    return _make


def _entry_creates() -> list[dict[str, object]]:
    """種類 entry の要素を ID ごとに作る操作を並べる。"""
    return [
        {"op": "create", "kind": "entry", "data": {"id": doc_id, "name": f"作成した {doc_id}"}}
        for doc_id in BULK_IDS
    ]


def _memo_creates() -> list[dict[str, object]]:
    """種類 memo_file の要素と本文のファイルを ID ごとに作る操作を並べる。"""
    return [
        {
            "op": "create",
            "kind": "memo_file",
            "data": {
                "path": f"{doc_id}.md",
                "name": f"作成した {doc_id}",
                "@body": f"# 本文 {doc_id}\n",
            },
        }
        for doc_id in BULK_IDS
    ]


def test_normal_when_bulk_records_created(
    make_bulk_records_source: Callable[[], DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """件数の上限の要素を、本文のファイルを持たない種類と持つ種類のそれぞれで、1 つのコミットにする（正常系）。"""
    # 準備
    direct = make_bulk_records_source()
    env = make_server(direct.spec)
    remote_before = run_git(direct.bare, "rev-parse", "develop").strip()
    # 実行
    entries = env.client.post(
        URL, json={"writes": _entry_creates(), "message": "docs: 項目を追加する"}
    )
    entries_text = (direct.develop / "entries.yaml").read_text(encoding="utf-8")
    memos = env.client.post(
        URL, json={"writes": _memo_creates(), "message": "docs: メモを追加する"}
    )
    listed = env.client.get("/sources/sample/docs")
    # 検証
    entries_data, memos_data = _json(entries), _json(memos)
    assert entries.status_code == 200, entries_data
    assert memos.status_code == 200, memos_data
    entry_results, memo_results = (
        objects(entries_data["results"]),
        objects(memos_data["results"]),
    )
    assert [(item["id"], item["status"]) for item in entry_results] == [
        (doc_id, "created") for doc_id in BULK_IDS
    ]
    assert [(item["id"], item["status"]) for item in memo_results] == [
        (f"memo/{doc_id}.md", "created") for doc_id in BULK_IDS
    ]
    first, second = (
        str(dig(entries_data, "commit", "sha")),
        str(dig(memos_data, "commit", "sha")),
    )
    assert run_git(direct.bare, "rev-list", f"{remote_before}..develop").split() == [second, first]
    assert _changed_files(direct, run_git, first) == ["entries.yaml"]
    assert _changed_files(direct, run_git, second) == [
        *(f"memo/{doc_id}.md" for doc_id in BULK_IDS),
        "memo/files.yaml",
    ]
    assert _git_state(direct, run_git) == (second, second, "")
    # 要求の前の内容が先頭からそのまま残り、後ろに指定の順で並ぶ
    assert entries_text.startswith(BULK_ENTRIES)
    assert objects(load_yaml(entries_text)["items"])[2:] == [
        {"id": doc_id, "name": f"作成した {doc_id}"} for doc_id in BULK_IDS
    ]
    assert {
        path.name: path.read_text(encoding="utf-8")
        for path in (direct.develop / "memo").glob("bulk-*.md")
    } == {f"{doc_id}.md": f"# 本文 {doc_id}\n" for doc_id in BULK_IDS}
    documents = {
        item["id"]: item["version"]
        for item in objects(_json(listed)["documents"])
        if "bulk-" in str(item["id"])
    }
    assert documents == {item["id"]: item["version"] for item in [*entry_results, *memo_results]}


def test_error_when_bulk_records_validation_failed(
    make_bulk_records_source: Callable[[], DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """1 件の違反で、同じ管理用の YAML へ追加する 1,000 件の全てを書き込まない（異常系）。"""
    # 準備
    direct = make_bulk_records_source()
    env = make_server(direct.spec)
    before = _git_state(direct, run_git)
    writes = _memo_creates()
    writes[500]["data"] = {"path": "bulk-0500.md", "name": 1, "@body": "# 本文 bulk-0500\n"}
    # 実行
    response = env.client.post(URL, json={"writes": writes, "message": "docs: 追加する"})
    # 検証
    data = _json(response)
    assert response.status_code == 422, data
    paths = [str(item["path"]) for item in objects(data["errors"])]
    assert paths
    assert [path for path in paths if not path.startswith("writes[500]")] == []
    assert (direct.develop / "memo/files.yaml").read_text(encoding="utf-8") == BULK_RECORDS_FILES[
        "memo/files.yaml"
    ]
    assert [path.name for path in (direct.develop / "memo").glob("*.md")] == ["m0.md"]
    assert _git_state(direct, run_git) == before


def test_error_when_too_many_operations(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """`writes` と `deletes` の合計で判定する（異常系）。"""
    # 準備
    direct = make_direct_commit_source(
        files={"notes/n1.yaml": "id: n1\nname: メモ 1\n"}, write_api_kinds=["note"]
    )
    env = make_server(direct.spec)
    before = _git_state(direct, run_git)
    body = {
        "writes": _creates(BULK_IDS),
        "deletes": [{"id": "n1", "expectedVersion": _version(direct.develop / "notes/n1.yaml")}],
        "message": "docs: 作成して削除する",
    }
    # 実行
    response = env.client.post(URL, json=body)
    # 検証
    data = _json(response)
    assert response.status_code == 400, data
    assert [item["path"] for item in objects(data["errors"])] == ["writes"]
    assert "1〜1000 件" in str(dig(data, "errors", 0, "reason"))
    assert "1001 件" in str(dig(data, "errors", 0, "reason"))
    assert [path.name for path in (direct.develop / "notes").glob("*.yaml")] == ["n1.yaml"]
    assert _git_state(direct, run_git) == before


def test_error_when_bulk_push_rejected(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
    install_hook: Callable[[Path, str, str], None],
) -> None:
    """新規のファイルと既存のファイルを、全て書き込みの前の内容に戻す（異常系）。"""
    # 準備
    committed = {
        f"notes/{doc_id}.yaml": f"id: {doc_id}\nname: 元の {doc_id}\n" for doc_id in BULK_IDS[:500]
    }
    direct = make_direct_commit_source(files=committed, write_api_kinds=["note"])
    install_hook(direct.bare, "pre-receive", "echo 'denied by policy' >&2\nexit 1")
    env = make_server(direct.spec)
    before = _git_state(direct, run_git)
    versions = {
        doc_id: content_hash(committed[f"notes/{doc_id}.yaml"]) for doc_id in BULK_IDS[:500]
    }
    body = {
        "writes": [*_replaces(versions), *_creates(BULK_IDS[500:])],
        "message": "docs: 置き換えて作成する",
    }
    # 実行
    response = env.client.post(URL, json=body)
    # 検証
    data = _json(response)
    assert response.status_code == 409, data
    assert data["type"] == "urn:project-index:error:PushRejectedError"
    assert "denied by policy" in str(data["reason"])
    assert before[2] == ""
    assert _git_state(direct, run_git) == before
    assert {
        f"notes/{path.name}": path.read_text(encoding="utf-8")
        for path in (direct.develop / "notes").glob("*.yaml")
    } == committed


def test_normal_when_create_records_without_id_key(
    make_direct_commit_source: Callable[..., DirectCommitSource],
    make_server: Callable[..., ServerEnv],
    run_git: Callable[..., str],
) -> None:
    """要素のスキーマが ID の列を持たない `records` の種類の `create` を、ID を指定せずに直コミットする（正常系）。"""
    # 準備
    config = direct_commit_config(kinds=("note", "rule_entry")).replace(
        "generators:\n", f"{RULE_ENTRY_ROW}generators:\n"
    )
    direct = make_direct_commit_source(
        config=config,
        files={
            **NOTES,
            "rules.yaml": RULE_ENTRIES,
            "schemas/rule-entry.schema.yaml": RULE_ENTRY_SCHEMA,
        },
        write_api_kinds=["note", "rule_entry"],
    )
    env = make_server(direct.spec)
    remote_before = run_git(direct.bare, "rev-parse", "develop").strip()
    # 実行
    response = env.client.post(
        URL,
        json={
            "writes": [
                {"op": "create", "kind": "rule_entry", "data": {"name": "ルール A"}},
                {"op": "create", "kind": "rule_entry", "data": {"name": "ルール B"}},
            ],
            "message": "docs: ルールを追加する",
        },
    )
    listed = env.client.get("/sources/sample/docs", params={"values": "true"})
    # 検証
    data = cast("YamlObject", response.json())
    documents = cast("YamlObject", listed.json())
    entries = [
        (dig(row, "id"), dig(row, "value"))
        for row in as_yaml_list(dig(documents, "documents"))
        if dig(row, "kind") == "rule_entry"
    ]
    assert response.status_code == 200, data
    assert data["applied"] is True
    assert [
        (dig(item, "status"), dig(item, "id")) for item in as_yaml_list(dig(data, "results"))
    ] == [
        ("created", "rules.yaml#1"),
        ("created", "rules.yaml#2"),
    ]
    assert run_git(direct.bare, "rev-parse", "develop~1").strip() == remote_before
    assert load_yaml(run_git(direct.bare, "show", "develop:rules.yaml")) == {
        "rules": [{"name": "既存のルール"}, {"name": "ルール A"}, {"name": "ルール B"}]
    }
    assert entries == [
        ("rules.yaml#0", {"name": "既存のルール"}),
        ("rules.yaml#1", {"name": "ルール A"}),
        ("rules.yaml#2", {"name": "ルール B"}),
    ]
