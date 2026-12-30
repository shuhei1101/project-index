import os
import shutil
import subprocess
from typing import TYPE_CHECKING, cast

import pytest

from project_index.shared.yaml_io import load_yaml as load_yaml_value

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from project_index.shared.json_types import YamlObject, YamlValue

GIT_ENV = {
    "GIT_AUTHOR_NAME": "tester",
    "GIT_AUTHOR_EMAIL": "tester@example.com",
    "GIT_COMMITTER_NAME": "tester",
    "GIT_COMMITTER_EMAIL": "tester@example.com",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
}


def dig(value: object, *keys: str | int) -> YamlValue:
    """YAML の値を辞書のキーと配列の位置でたどった値を返す（たどれなければ KeyError・IndexError）。"""
    # テストが指定するのは YAML から読んだ値
    current = cast("YamlValue", value)
    for key in keys:
        match current, key:
            case list(), int():
                current = current[key]
            case dict(), str():
                current = current[key]
            case _:
                raise KeyError(key)
    return current


def objects(value: object) -> list[YamlObject]:
    """要素がマッピングと分かっている YAML の配列を返す。"""
    return cast("list[YamlObject]", value)


def strings(value: object) -> list[str]:
    """要素が文字列と分かっている YAML の配列を返す。"""
    return cast("list[str]", value)


def contents(value: object) -> str | list[YamlValue] | YamlObject:
    """`in` で調べる YAML の値（文字列・配列・マッピングのどれか）を返す。"""
    return cast("str | list[YamlValue] | YamlObject", value)


def load_yaml(text: str) -> YamlObject:
    """最上位がマッピングと分かっている YAML の文字列を読む。"""
    return cast("YamlObject", load_yaml_value(text))


@pytest.fixture
def run_git() -> Callable[..., str]:
    """git を実行して標準出力を返す関数を返す。"""

    def _run(cwd: Path, *args: str, env: dict[str, str] | None = None) -> str:
        result = subprocess.run(
            ["git", *args],
            cwd=cwd,
            check=True,
            capture_output=True,
            text=True,
            env={**os.environ, **GIT_ENV, **(env or {})},
        )
        return result.stdout

    return _run


@pytest.fixture
def write_files() -> Callable[[Path, dict[str, str]], None]:
    """フォルダの下に、パス → 内容のファイルを書く関数を返す。"""

    def _write(root: Path, files: dict[str, str]) -> None:
        for name, content in files.items():
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                # 既にある: 大きさと更新日時が同じでも git が変更を検出するように置き換える
                _replace_file(target, content)
            else:
                # 無い: 新しく作る
                target.write_text(content, encoding="utf-8")

    return _write


def _replace_file(target: Path, content: str) -> None:
    """既にあるファイルを、権限と親フォルダの更新日時を変えずに、別の inode のファイルに置き換える。"""
    folder = target.parent.stat()
    temp = target.with_name(f".{target.name}.tmp")
    temp.write_text(content, encoding="utf-8")
    shutil.copymode(target, temp)
    temp.replace(target)
    # ワークツリーのたどり直しの判定に使用されるため、上書きと同じく変えない
    os.utime(target.parent, ns=(folder.st_atime_ns, folder.st_mtime_ns))


@pytest.fixture
def git_repo(
    tmp_path: Path,
    run_git: Callable[..., str],
    write_files: Callable[[Path, dict[str, str]], None],
) -> Callable[..., Path]:
    """ファイルを commit した git リポジトリを作る関数を返す。"""

    def _create(
        files: dict[str, str],
        name: str = "repo",
        branch: str = "develop",
        date: str | None = None,
    ) -> Path:
        root = tmp_path / name
        root.mkdir(parents=True)
        run_git(root, "init", "-b", branch)
        write_files(root, files)
        run_git(root, "add", "-A")
        run_git(root, "commit", "-m", "init", env=_date_env(date))
        return root

    return _create


def _date_env(date: str | None) -> dict[str, str]:
    """commit の日時を固定する環境変数を返す。"""
    if date is None:
        return {}
    return {"GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date}


@pytest.fixture
def commit_all(
    run_git: Callable[..., str],
    write_files: Callable[[Path, dict[str, str]], None],
) -> Callable[..., str]:
    """ファイルを書き換えて commit し、commit の SHA を返す関数を返す。"""

    def _commit(
        repo: Path,
        files: dict[str, str],
        message: str = "update",
        *,
        date: str | None = None,
        delete: tuple[str, ...] = (),
    ) -> str:
        write_files(repo, files)
        for name in delete:
            (repo / name).unlink()
        run_git(repo, "add", "-A")
        run_git(repo, "commit", "-m", message, env=_date_env(date))
        return run_git(repo, "rev-parse", "HEAD").strip()

    return _commit
