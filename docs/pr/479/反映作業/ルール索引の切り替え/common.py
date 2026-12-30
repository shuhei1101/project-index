"""『ルール索引の切り替え』のスクリプトが共有する、対象の固定値と索引の編集・照合の処理。"""

from __future__ import annotations

import json
import os
import random
import re
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

# 端末のフックと MCP サーバーが使用する rule-inject
RULE_INJECT = Path("/home/shuhei2441/repo/rule-inject/.claude/worktrees/develop")
sys.path.insert(0, str(RULE_INJECT / "src"))
try:
    from rule_inject.features.index import match_path, match_tool, read_index_text
    from rule_inject.features.index.types import IndexEntry, MatchedRule
except ImportError as error:
    print("前提確認: failed")
    print(f"{RULE_INJECT} の rule_inject を import できない: {error}")
    sys.exit(1)

# 端末の rule-inject が参照する knowledge の develop の worktree
KNOWLEDGE = Path("/home/shuhei2441/repo/knowledge/.claude/worktrees/develop")
INDEX_NAME = "rules.yaml"
BRANCH = "develop"
OLD_REF = "design-schemas/v16.0.2"
# 変更前のタグを指定するエントリの数
OLD_ENTRY_COUNT = 40
PROJECT = "project-index"
# 変更後の文書を案内するエントリが、既に適用先に持つプロジェクト
MIGRATED_PROJECT = "rule-inject"
# 切り替えの影響を受けないことを確認する、どの索引にも記載の無いリポジトリの名前
OTHER_PROJECT = "sample-project"
OLD_REFS: frozenset[str | None] = frozenset({OLD_REF})
NEW_REFS: frozenset[str | None] = frozenset({None})
EXCLUDE_LINE = f'      - "**/{PROJECT}/**"'
EXCLUDE_ARGS_LINE = f"        - {PROJECT}"
# モジュール構成の設計書の、フォルダ・種類・ID の接頭辞。knowledge#819 が、変更後の文書を案内するエントリから
# モジュール構成を除外するため、変更前の文書が案内されないことのみを必須にする
MODULE_FOLDER = "docs/module/"
MODULE_KIND = "module"
MODULE_ID_PREFIX = "MOD-"
V_MODEL_RULE = "docs/rule/dev-v-model.yaml"
WRITE_TOOL = "mcp__plugin_project-index_project-index__write_docs"
# git の 1 回の実行の上限（秒）。実測の最長 4.4 秒に、負荷と通信の遅延を見込んだ余裕を加えた値
GIT_TIMEOUT_SECONDS = 60
# origin との通信の試行回数の上限。最も長い `publish` は、fetch 3 回・push 3 回・push の前の再判定の fetch 2 回で
# 8 × 60 秒 + 間隔 12 秒 = 492 秒になり、コマンドの待ちの上限（600 秒）に収まる。4 回にすると 600 秒を超える
NETWORK_ATTEMPTS = 3
# 再試行の間隔の基準（秒）。試行ごとに 2 倍にし、ジッターで 50〜100% にする
RETRY_BASE_SECONDS = 2
# 一時的な通信エラーの stderr。認証の失敗と push の拒否は含めない
TRANSIENT_ERROR = re.compile(
    r"Could not resolve host|Temporary failure in name resolution|Failed to connect"
    r"|Couldn't connect|Connection (?:timed out|reset|refused|closed)|Operation timed out"
    r"|requested URL returned error: 5\d\d|RPC failed|early EOF|unexpected disconnect"
    r"|SSL_ERROR_SYSCALL|SSL_read|GnuTLS recv error",
    re.IGNORECASE,
)
APPLY_SUBJECT = (
    "ルール索引の設計書のスキーマの案内を、project-index も design-schemas/v17.0.0 以降へ切り替える"
)
REVERT_SUBJECT = "ルール索引の設計書のスキーマの案内の、project-index の切り替えを取り消す"


class StepError(Exception):
    """手順の失敗。`step` は結果の行の手順の名前。"""

    def __init__(self, *, step: str, reason: str) -> None:
        super().__init__(reason)
        self.step = step


class TransientError(StepError):
    """再試行で解消する見込みがある、origin との通信の失敗。"""


@dataclass(frozen=True, slots=True, kw_only=True)
class Case:
    """照合を確認する操作 1 つ。"""

    # 失敗した操作を示す表示名
    name: str
    # 案内されるルール（索引の `rule` の値）
    rule: str
    # 索引のエントリとの照合
    match: Callable[[Sequence[IndexEntry]], list[MatchedRule]]
    # 切り替えの前と後に案内される文書の `ref`。`ref` を指定しない案内は None
    before: frozenset[str | None]
    after: frozenset[str | None]
    # 変更後の文書の案内が無い索引も合格にするか
    allows_no_new: bool = False

    def accepts(self, refs: frozenset[str | None], *, switched_index: bool) -> bool:
        """案内された文書の `ref` が、切り替えの前か後の期待に合うかを返却する。"""
        expected = self.after if switched_index else self.before
        return refs == expected or (self.allows_no_new and expected == NEW_REFS and not refs)


def run_git(step: str, *args: str, cwd: Path = KNOWLEDGE) -> str:
    """git を 1 回実行して標準出力を返却する。失敗は StepError にする。"""
    command = ["git", *args]
    try:
        done = subprocess.run(
            command,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_SECONDS,
            # stderr を英語にして分類し、認証の入力待ちで止まらないようにする
            env={**os.environ, "LC_ALL": "C", "GIT_TERMINAL_PROMPT": "0"},
        )
    except subprocess.TimeoutExpired as error:
        raise TransientError(
            step=step, reason=f"{' '.join(command)}\n{GIT_TIMEOUT_SECONDS} 秒を過ぎた"
        ) from error
    if done.returncode != 0:
        kind = TransientError if TRANSIENT_ERROR.search(done.stderr) else StepError
        raise kind(step=step, reason=f"{' '.join(command)}\n{done.stderr.strip()}")
    return done.stdout


def wait_before_retry(attempt: int) -> None:
    """`attempt` 回目（1 始まり）の失敗の後、再試行の間隔だけ待つ。"""
    limit = RETRY_BASE_SECONDS * (1 << (attempt - 1))
    time.sleep(random.SystemRandom().uniform(limit / 2, limit))


def run_git_network(step: str, *args: str) -> str:
    """origin と通信する冪等な git を、一時的な通信エラーの場合のみ上限まで再試行する。"""
    for attempt in range(1, NETWORK_ATTEMPTS):
        try:
            return run_git(step, *args)
        except TransientError:
            wait_before_retry(attempt)
    return run_git(step, *args)


def contains(step: str, descendant: str, commit: str) -> bool:
    """`descendant` の履歴が `commit` を含むかを返却する。"""
    return not run_git(step, "rev-list", "-n", "1", commit, "--not", descendant).strip()


def push_commit(step: str, commit: str, ref: str) -> None:
    """コミットを origin の develop へプッシュする。再試行の前に、プッシュ済みかを再判定する。"""
    attempt = 1
    while True:
        try:
            if attempt > 1:
                run_git(step, "fetch", "origin", f"+refs/heads/{BRANCH}:{ref}")
                if contains(step, ref, commit):
                    return
            run_git(step, "push", "origin", f"{commit}:refs/heads/{BRANCH}")
        except TransientError:
            if attempt == NETWORK_ATTEMPTS:
                raise
            wait_before_retry(attempt)
            attempt += 1
        else:
            return


def split_entries(text: str) -> tuple[list[str], list[list[str]]]:
    """索引を、エントリの前の行と、エントリごとの行に分ける。"""
    lines = text.splitlines()
    starts = [i for i, line in enumerate(lines) if line.startswith("  - ")]
    if not starts:
        raise StepError(step="前提確認", reason=f"{INDEX_NAME} にエントリが無い")
    ends = [*starts[1:], len(lines)]
    return lines[: starts[0]], [lines[a:b] for a, b in zip(starts, ends, strict=True)]


def join_entries(head: Sequence[str], blocks: Sequence[Sequence[str]]) -> str:
    """`split_entries` の逆に、索引の文字列へ戻す。"""
    return "\n".join([*head, *(line for block in blocks for line in block)]) + "\n"


def is_old(block: Sequence[str]) -> bool:
    """変更前のタグを指定するエントリかを返却する。"""
    return any(OLD_REF in line for line in block)


def rule_of(block: Sequence[str]) -> str:
    """エントリの `rule` の値を返却する。"""
    return block[0].removeprefix("  - rule: ").strip()


def key_range(block: Sequence[str], key: str) -> tuple[int, int] | None:
    """エントリの中の、キーの行と、その値の行の範囲を返却する。キーが無ければ None。"""
    start = next((i for i, line in enumerate(block) if line.startswith(f"    {key}:")), None)
    if start is None:
        return None
    end = start + 1
    while end < len(block) and block[end].startswith("      "):
        end += 1
    return start, end


def add_to_list(block: Sequence[str], keys: Sequence[str], value: str) -> list[str]:
    """入れ子のキーが指すリスト（1 行の書式と複数行の書式の両方）の末尾に値を加える。既にあれば変えない。"""
    result = list(block)
    line = list_line(result, keys)
    if line is None or value in list_values(result, keys):
        return result
    inline = re.fullmatch(r"(\s*\w+: \[)(.*)(\])", result[line])
    if inline is not None:
        result[line] = f"{inline[1]}{inline[2]}, {value}{inline[3]}"
        return result
    end = line + 1
    while end < len(result) and result[end].lstrip().startswith("- "):
        end += 1
    indent = result[end - 1][: len(result[end - 1]) - len(result[end - 1].lstrip())]
    result.insert(end, f"{indent}- {value}")
    return result


def remove_from_list(block: Sequence[str], keys: Sequence[str], value: str) -> list[str]:
    """`add_to_list` が加えた値のみを取り除く。"""
    result = list(block)
    line = list_line(result, keys)
    if line is None or value not in list_values(result, keys):
        return result
    if "[" in result[line]:
        result[line] = result[line].replace(f", {value}]", "]").replace(f", {value},", ",")
        return result
    end = line + 1
    while result[end].strip() != f"- {value}":
        end += 1
    del result[end]
    return result


def list_line(block: Sequence[str], keys: Sequence[str]) -> int | None:
    """エントリの入れ子のキー（`exclude_args` → `source` など）の行の位置を返却する。"""
    found = key_range(block, keys[0])
    if found is None:
        return None
    if len(keys) == 1:
        return found[0]
    return next((i for i in range(*found) if block[i].startswith(f"      {keys[1]}:")), None)


def list_values(block: Sequence[str], keys: Sequence[str]) -> list[str]:
    """入れ子のキーが指すリストの値を、記載のまま返却する。"""
    line = list_line(block, keys)
    if line is None:
        return []
    inline = block[line].split(":", 1)[1].strip()
    if inline:
        return [value.strip() for value in inline.strip("[]").split(",")]
    values: list[str] = []
    for item in block[line + 1 :]:
        if not item.lstrip().startswith("- "):
            break
        values.append(item.lstrip().removeprefix("- "))
    return values


def is_new(block: Sequence[str], rules: frozenset[str]) -> bool:
    """移行済みのプロジェクトに、変更後の文書を案内するエントリかを返却する。"""
    if is_old(block) or rule_of(block) not in rules:
        return False
    paths = list_values(block, ["paths"])
    return MIGRATED_PROJECT in list_values(block, ["args", "source"]) or any(
        path.startswith(f'"**/{MIGRATED_PROJECT}/') for path in paths
    )


def exclude_project(block: Sequence[str]) -> list[str]:
    """変更前のエントリに、project-index を除外する条件を加える。既にある条件は加えない。"""
    result = add_to_list(block, ["exclude"], f'"**/{PROJECT}/**"')
    result = add_to_list(result, ["exclude_args", "source"], PROJECT)
    # knowledge#815 が起動したプロジェクトでの除外を追加した後は、その条件にも加える
    return add_to_list(result, ["projects", "exclude"], PROJECT)


def include_project(block: Sequence[str]) -> list[str]:
    """`exclude_project` が加えた条件のみを取り除く。"""
    result = remove_from_list(block, ["exclude"], f'"**/{PROJECT}/**"')
    result = remove_from_list(result, ["exclude_args", "source"], PROJECT)
    return remove_from_list(result, ["projects", "exclude"], PROJECT)


def project_paths(block: Sequence[str]) -> list[str]:
    """移行済みのプロジェクトの適用先のパスを、project-index のパスに置き換えて返却する。"""
    prefix = f'"**/{MIGRATED_PROJECT}/'
    return [
        path.replace(prefix, f'"**/{PROJECT}/', 1)
        for path in list_values(block, ["paths"])
        if path.startswith(prefix)
    ]


def add_target(block: Sequence[str]) -> list[str]:
    """変更後の文書を案内するエントリの適用先に、project-index を加える。"""
    result = list(block)
    for path in project_paths(block):
        result = add_to_list(result, ["paths"], path)
    return add_to_list(result, ["args", "source"], PROJECT)


def remove_target(block: Sequence[str]) -> list[str]:
    """`add_target` が加えた適用先のみを取り除く。"""
    result = list(block)
    for path in project_paths(block):
        result = remove_from_list(result, ["paths"], path)
    return remove_from_list(result, ["args", "source"], PROJECT)


def convert(
    text: str,
    old: Callable[[Sequence[str]], list[str]],
    new: Callable[[Sequence[str]], list[str]],
) -> str:
    """変更前と変更後の文書を案内するエントリのみを書き換えた索引を返却する。"""
    head, blocks = split_entries(text)
    old_count = sum(is_old(block) for block in blocks)
    if old_count != OLD_ENTRY_COUNT:
        raise StepError(
            step="前提確認",
            reason=f"{OLD_REF} のエントリが {old_count} 件ある（想定は {OLD_ENTRY_COUNT} 件）",
        )
    rules = frozenset(rule_of(block) for block in blocks if is_old(block))
    if not any(is_new(block, rules) for block in blocks):
        raise StepError(step="前提確認", reason="変更後の文書を案内するエントリが無い")
    return join_entries(
        head,
        [old(b) if is_old(b) else new(b) if is_new(b, rules) else b for b in blocks],
    )


def switched(text: str) -> str:
    """project-index も変更後の文書へ切り替えた索引を返却する。切り替え済みなら同じ文字列になる。"""
    return convert(text, exclude_project, add_target)


def restored(text: str) -> str:
    """`switched` が加えた条件と適用先のみを取り除いた索引を返却する。"""
    return convert(text, include_project, remove_target)


def _sample_paths(glob: str) -> list[str]:
    """glob の波括弧を展開し、ワイルドカードを固定の名前に置き換えた相対パスを返却する。"""
    match = re.search(r"\{([^}]*)\}", glob)
    if match is not None:
        return [
            path
            for option in match.group(1).split(",")
            for path in _sample_paths(glob[: match.start()] + option + glob[match.end() :])
        ]
    path = glob.removeprefix("**/").replace("**/", "sample/").replace("**", "sample.py")
    return [path.replace("*", "sample")]


def _path_match(path: str) -> Callable[[Sequence[IndexEntry]], list[MatchedRule]]:
    """ファイルへの書き込みとの照合を作る。"""
    return lambda entries: match_path(entries, path, "write")


def _tool_match(
    source: str, operation: dict[str, str]
) -> Callable[[Sequence[IndexEntry]], list[MatchedRule]]:
    """`write_docs` の呼び出しとの照合を作る。"""
    return lambda entries: match_tool(
        entries, WRITE_TOOL, {"source": source, "operations": [{**operation}]}
    )


def _list_values(block: Sequence[str], key: str) -> list[str]:
    """`args` の中のキーの値の並びを返却する（1 行のリストとブロックのリストの両方）。"""
    start = next((i for i, line in enumerate(block) if line.startswith(f"      {key}:")), None)
    if start is None:
        return []
    inline = block[start].split(":", 1)[1].strip()
    if inline:
        return [value.strip(" \"'") for value in inline.strip("[]").split(",")]
    values: list[str] = []
    for line in block[start + 1 :]:
        if not line.startswith("        - "):
            break
        values.append(line.removeprefix("        - ").strip(" \"'"))
    return values


def _sample_ids(pattern: str) -> list[str]:
    """`re:^SC-`・`re:^(NFR|ARCH)-` の形のパターンに該当する文書 ID を返却する。"""
    body = pattern.removeprefix("re:^").removesuffix("-").strip("()")
    return [f"{prefix}-1-1" for prefix in body.split("|")]


def build_cases(text: str) -> list[Case]:
    """変更前のエントリの全ての条件について、3 種類のリポジトリの操作を作る。"""
    cases: list[Case] = []
    for block in (b for b in split_entries(text)[1] if is_old(b)):
        rule = rule_of(block)
        paths = key_range(block, "paths")
        globs = (
            [
                line.strip().removeprefix("- ").strip("\"'")
                for line in block[paths[0] + 1 : paths[1]]
            ]
            if paths
            else []
        )
        operations = [{"kind": kind} for kind in _list_values(block, "operations.kind")]
        operations += [
            {"id": sample}
            for pattern in _list_values(block, "operations.id")
            for sample in _sample_ids(pattern)
        ]
        for project, before, after in (
            (PROJECT, OLD_REFS, NEW_REFS),
            (MIGRATED_PROJECT, NEW_REFS, NEW_REFS),
            (OTHER_PROJECT, OLD_REFS, OLD_REFS),
        ):
            root = f"/home/shuhei2441/repo/{project}/.claude/worktrees/develop"
            for relative in (path for glob in globs for path in _sample_paths(glob)):
                cases.append(
                    Case(
                        name=f"{project}: {relative}",
                        rule=rule,
                        match=_path_match(f"{root}/{relative}"),
                        before=before,
                        after=after,
                        allows_no_new=relative.startswith(MODULE_FOLDER),
                    )
                )
            for operation in operations:
                cases.append(
                    Case(
                        name=f"{project}: write_docs {json.dumps(operation)}",
                        rule=rule,
                        match=_tool_match(project, operation),
                        before=before,
                        after=after,
                        allows_no_new=operation.get("kind") == MODULE_KIND
                        or operation.get("id", "").startswith(MODULE_ID_PREFIX),
                    )
                )
    empty = frozenset[str | None]()
    for project, before, after in (
        (PROJECT, empty, NEW_REFS),
        (MIGRATED_PROJECT, NEW_REFS, NEW_REFS),
        (OTHER_PROJECT, empty, empty),
    ):
        for relative in ("src/sample/service.py", "hooks/run.py", "scripts/sample.py"):
            root = f"/home/shuhei2441/repo/{project}/.claude/worktrees/develop"
            cases.append(
                Case(
                    name=f"{project}: {relative}",
                    rule=V_MODEL_RULE,
                    match=_path_match(f"{root}/{relative}"),
                    before=before,
                    after=after,
                )
            )
    return cases


def failed_cases(text: str, *, switched_index: bool) -> tuple[list[str], int]:
    """索引と全ての操作を照合し、期待と違う操作の説明と、照合した操作の数を返却する。"""
    content = read_index_text(str(KNOWLEDGE / INDEX_NAME), text, {})
    entries = [outcome.entry for outcome in content.outcomes if outcome.entry is not None]
    if len(entries) != len(content.outcomes):
        raise StepError(step="索引の読み込み", reason="読み飛ばされるエントリがある")
    failures: list[str] = []
    cases = build_cases(text)
    for case in cases:
        location = str(KNOWLEDGE / case.rule)
        tools = [t for r in case.match(entries) if r.location == location for t in r.read_tools]
        refs = frozenset(
            None if (ref := tool.args.get("ref")) is None else str(ref) for tool in tools
        )
        if not case.accepts(refs, switched_index=switched_index):
            expected = case.after if switched_index else case.before
            failures.append(
                f"{case.name}（{case.rule}）: {sorted(map(str, refs))}（期待は {sorted(map(str, expected))}）"
            )
    return failures, len(cases)


def commit_index(step: str, updated: str, subject: str, ref: str) -> str:
    """端末の worktree とブランチを切り替えずに、一時の worktree でコミットし、その SHA を返却する。"""
    folder = KNOWLEDGE.parent / "reflection-rule-index-project-index"
    # 前の実行が強制終了で残した一時の worktree
    if folder.exists():
        run_git(step, "worktree", "remove", "--force", str(folder))
    run_git(step, "worktree", "add", "--detach", str(folder), ref)
    try:
        (folder / INDEX_NAME).write_text(updated, encoding="utf-8")
        body = "https://github.com/shuhei1101/project-index/issues/478 の移行に合わせる。"
        run_git(step, "commit", "-m", subject, "-m", body, "--", INDEX_NAME, cwd=folder)
        return run_git(step, "rev-parse", "HEAD", cwd=folder).strip()
    finally:
        run_git(step, "worktree", "remove", "--force", str(folder))


def publish(
    step: str, transform: Callable[[str], str], subject: str, *, switched_index: bool
) -> None:
    """origin の develop への反映と、端末の worktree への取り込みを、未適用のもののみ実行する。"""
    ref = "refs/reflection/rule-index-project-index"
    run_git_network(step, "fetch", "origin", f"+refs/heads/{BRANCH}:{ref}")
    if not contains("前提確認", ref, "HEAD"):
        raise StepError(
            step="前提確認", reason=f"{KNOWLEDGE} に、origin へ未プッシュのコミットがある"
        )
    text = run_git(step, "show", f"{ref}:{INDEX_NAME}")
    updated = transform(text)
    failures, _ = failed_cases(updated, switched_index=switched_index)
    if failures:
        raise StepError(step="検証", reason="\n".join(failures))
    print("検証: ok")
    target = ref
    if updated == text:
        print(f"{step}: skipped")
    else:
        target = commit_index(step, updated, subject, ref)
        push_commit(step, target, ref)
        print(f"{step}: changed")
    merge_step = "端末の worktree への取り込み"
    if contains(merge_step, "HEAD", target):
        print(f"{merge_step}: skipped")
        return
    run_git(merge_step, "merge", "--ff-only", target)
    print(f"{merge_step}: changed")


def check_worktree() -> str:
    """端末の worktree が develop で、未コミットの変更が無いことを確認し、索引の内容を返却する。"""
    branch = run_git("前提確認", "branch", "--show-current").strip()
    if branch != BRANCH:
        raise StepError(
            step="前提確認", reason=f"{KNOWLEDGE} のブランチが {branch}（想定は {BRANCH}）"
        )
    changed = run_git("前提確認", "status", "--porcelain", "--untracked-files=no").strip()
    if changed:
        raise StepError(step="前提確認", reason=f"{KNOWLEDGE} に未コミットの変更がある\n{changed}")
    return (KNOWLEDGE / INDEX_NAME).read_text(encoding="utf-8")


def report(error: StepError) -> int:
    """失敗した手順の結果の行と理由を出力し、終了コードを返却する。"""
    print(f"{error.step}: failed")
    print(error)
    return 1
