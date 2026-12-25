"""mdmark の読み込み先の固定の各スクリプトが使用する対象と計画。"""

import difflib
import http
import http.client
import json
import re
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import cast

# mdmark のリポジトリ（バージョンのタグを取る）
MDMARK_REPO = "https://github.com/shuhei1101/mdmark.git"
# 追従するバージョンのタグ（`v{X.Y.Z}`）を持つファイル。配布元では空で、配布先へコピーする際に記載される
VERSION_FILE = Path(__file__).resolve().parent / "追従バージョン.txt"
# バージョンのタグの書式
VERSION_TAG = re.compile(r"v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)")
# npm のパッケージ名と registry の URL
PACKAGE = "@shuhei_nishikawa/mdmark"
REGISTRY = f"https://registry.npmjs.org/{PACKAGE}"
# 配布先のリポジトリの直下に作る準拠バージョンのファイル
COMPLIANCE_FILE = "mdmark-version.ini"
# 書き換える対象から除外するパスの先頭（経緯の記録・バックアップ）とファイル名（変更履歴・ロックファイル）
EXCLUDED_PREFIXES = ("docs/pr/", ".bk/", "bk/")
EXCLUDED_NAMES = frozenset(
    {"CHANGELOG.md", "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "uv.lock", COMPLIANCE_FILE}
)
# 読み込むファイルの大きさの上限（バイト）。これより大きいファイルは生成物として扱う
MAX_FILE_BYTES = 2_000_000
# 書き換えるファイルの数の上限。超えたら想定外として止める
MAX_CHANGED_FILES = 100
# 残りの参照の行を出力する文字数の上限（ビルドした生成物の長い行を切り詰める）
MAX_LINE_CHARS = 200
# 一時的な通信エラーの再試行（回数 3・間隔 5 秒。1 回の打ち切り 30 秒と合わせ、待ちの合計を 300 秒以内に収める）
RETRY_COUNT = 3
RETRY_INTERVAL_SECONDS = 5
REQUEST_TIMEOUT_SECONDS = 30
ALLOWED_URL_PREFIX = "https://"
GIT = "git"
# 時間切れを表す終了コード（coreutils の timeout と同じ値）
TIMEOUT_RETURNCODE = 124

# 参照のバージョンの部分（develop・ブランチ名・バージョン）。テンプレートの変数（`${version}` 等）は該当しない
REF = r"(?:develop|master|main|latest|v?\d+(?:\.\d+){0,2}(?:[-+][\w.]+)?)"
# jsDelivr の配布物の URL（gh と、npm のパッケージ名 2 つ。npm の mdmark は公開されていない名前）
CDN_DIST = re.compile(
    rf"https://cdn\.jsdelivr\.net/(?:gh/shuhei1101/mdmark|npm/mdmark|npm/{PACKAGE})@{REF}/dist/"
)
# jsDelivr の gh の配布物以外の URL（schemas 等。npm のパッケージは dist/ のみを持つ）
CDN_GH_OTHER = re.compile(rf"https://cdn\.jsdelivr\.net/gh/shuhei1101/mdmark@{REF}/(?!dist/)")
# raw.githubusercontent.com の URL
RAW = re.compile(rf"https://raw\.githubusercontent\.com/shuhei1101/mdmark/{REF}/")
# GitHub の参照（npm の依存・npx）
GITHUB_REF = re.compile(rf"github:shuhei1101/mdmark#{REF}(?![\w.\-])")
# mdmark.config.yaml の手元のバージョン
CONFIG_VERSION = re.compile(r"^(version:[ \t]*)(['\"]?)(develop|v\d+\.\d+\.\d+)\2[ \t]*$", re.M)
# commit の ID を指す参照（jsDelivr・raw.githubusercontent.com・GitHub の参照）。意図した固定の可能性があるため書き換えない
COMMIT_REF = re.compile(
    r"(?:cdn\.jsdelivr\.net/gh/shuhei1101/mdmark@|raw\.githubusercontent\.com/shuhei1101/mdmark/"
    r"|github:shuhei1101/mdmark#)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}(?![\w.\-])"
)
# integrity の値を持つ配布物の参照（HTML のタグの属性と、import map の integrity の項目）
INTEGRITY_REF = re.compile(
    rf"<[^<>]*{CDN_DIST.pattern}[^<>]*\bintegrity=[^<>]*>"
    rf"|<[^<>]*\bintegrity=[^<>]*{CDN_DIST.pattern}[^<>]*>"
    rf"|{CDN_DIST.pattern}[^\"'\s]*[\"']\s*:\s*[\"']sha(?:256|384|512)-"
)
# 書き換えずに残る develop の参照（テンプレートの既定値で develop を指す mdmark の URL など）
DEVELOP_LITERAL = re.compile(r"mdmark@[^\s\"'`]*\{\{[^}]*develop|mdmark@[^\s]*\bdevelop\b")


def run(command: list[str]) -> subprocess.CompletedProcess[str]:
    """コマンドを実行して結果を返却する。時間切れは終了コード `TIMEOUT_RETURNCODE` の失敗にする。"""
    try:
        return subprocess.run(
            command, capture_output=True, text=True, timeout=REQUEST_TIMEOUT_SECONDS, check=False
        )
    except subprocess.TimeoutExpired as error:
        return subprocess.CompletedProcess(command, TIMEOUT_RETURNCODE, "", str(error))


def failure_detail(result: subprocess.CompletedProcess[str]) -> str:
    """失敗したコマンドと stderr を、出力に載せる文字列で返却する。"""
    command = cast("list[str]", result.args)
    return f"{' '.join(command)}\n{result.stderr}"


def target_root(argv: list[str]) -> tuple[Path, bool]:
    """引数から対象のリポジトリの場所と --dry-run の有無を返却する。"""
    args = list(argv)
    dry_run = bool(args) and args[-1] == "--dry-run"
    if dry_run:
        _ = args.pop()
    if len(args) > 1 or any(a.startswith("-") for a in args):
        message = f"受け付けない引数: {argv}"
        raise ValueError(message)
    root = Path(args[0] if args else ".").resolve()
    probe = run([GIT, "-C", str(root), "rev-parse", "--show-toplevel"])
    if probe.returncode != 0:
        message = f"リポジトリを確認できません: {root}\n{failure_detail(probe)}"
        raise ValueError(message)
    if Path(probe.stdout.strip()).resolve() != root:
        message = f"リポジトリの直下ではありません: {root}"
        raise ValueError(message)
    return root, dry_run


def list_tags() -> str:
    """mdmark のタグの一覧を返却する（失敗と時間切れは再試行し、上限に達したら `RuntimeError`）。"""
    command = [GIT, "ls-remote", "--tags", "--refs", "--", MDMARK_REPO, "refs/tags/v*"]
    last_error = ""
    for attempt in range(RETRY_COUNT):
        result = run(command)
        if result.returncode == 0:
            return result.stdout
        last_error = failure_detail(result)
        if attempt < RETRY_COUNT - 1:
            time.sleep(RETRY_INTERVAL_SECONDS)
    raise RuntimeError(last_error)


def latest_version() -> str:
    """mdmark のバージョンのタグのうち最大のバージョン（先頭の v を除く）を返却する。"""
    versions = [
        (int(m.group(1)), int(m.group(2)), int(m.group(3)))
        for m in re.finditer(r"refs/tags/v(\d+)\.(\d+)\.(\d+)$", list_tags(), re.M)
    ]
    if not versions:
        message = "mdmark のバージョンのタグがありません"
        raise RuntimeError(message)
    return ".".join(str(n) for n in max(versions))


def parse_tag(tag: str) -> tuple[int, int, int] | None:
    """`v{X.Y.Z}` のタグを、大小を比べる数の組にする（書式でなければ None）。"""
    matched = VERSION_TAG.fullmatch(tag)
    if matched is None:
        return None
    return int(matched[1]), int(matched[2]), int(matched[3])


def target_version(*, allow_latest: bool) -> str:
    """追従するバージョン（先頭の v を除く）を返却する。

    ファイルが空の場合は、`allow_latest` が真なら最新のタグのバージョンを返却し、偽なら `RuntimeError`。
    """
    if not VERSION_FILE.is_file():
        message = f"追従するバージョンのファイルがありません: {VERSION_FILE}"
        raise RuntimeError(message)
    tag = VERSION_FILE.read_text(encoding="utf-8").strip()
    # 空（配布元の状態）: 計画を出すときのみ、最新のタグを対象にする
    if not tag:
        if allow_latest:
            return latest_version()
        message = (
            f"追従するバージョンが空です。タグ（v{{X.Y.Z}}）を記載してください: {VERSION_FILE}"
        )
        raise RuntimeError(message)
    # タグの書式でない値: 参照の書き換えに使用できない
    if parse_tag(tag) is None:
        message = f"追従するバージョンがタグの書式（v{{X.Y.Z}}）ではありません: {tag!r}"
        raise RuntimeError(message)
    return tag.removeprefix("v")


def tag_exists(version: str) -> bool:
    """mdmark のリポジトリに、そのバージョンのタグがあるかを返却する。"""
    return any(line.endswith(f"\trefs/tags/v{version}") for line in list_tags().splitlines())


def ensure_not_older(root: Path, version: str) -> None:
    """追従するバージョンが、配布先の準拠バージョンより前なら `RuntimeError`（準拠バージョンのファイルが無ければ比べない）。"""
    ini = root / COMPLIANCE_FILE
    if not ini.exists():
        return
    current = ini.read_text(encoding="utf-8").partition("\n")[0].strip()
    current_parts = parse_tag(current)
    target_parts = parse_tag(f"v{version}")
    # 大小を比べられない: 参照を前のバージョンへ戻さないことを確認できない
    if current_parts is None or target_parts is None:
        message = (
            f"{COMPLIANCE_FILE} の 1 行目がタグの書式（v{{X.Y.Z}}）ではありません: {current!r}"
        )
        raise RuntimeError(message)
    if target_parts < current_parts:
        message = f"追従するバージョン v{version} が、{COMPLIANCE_FILE} の {current} より前です"
        raise RuntimeError(message)


def http_status(url: str) -> tuple[int, bytes]:
    """URL を取得して状態と本文を返却する（4xx は例外にしない。5xx と通信エラーは再試行する）。"""
    if not url.startswith(ALLOWED_URL_PREFIX):
        message = f"https の URL のみ取得します: {url}"
        raise RuntimeError(message)
    last_error: Exception | None = None
    for attempt in range(RETRY_COUNT):
        try:
            request = urllib.request.Request(url, headers={"Accept": "application/json"})  # noqa: S310 先頭で https に限る
            with cast(
                "http.client.HTTPResponse",
                urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS),  # noqa: S310 先頭で https に限る
            ) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as error:
            if error.code < http.HTTPStatus.INTERNAL_SERVER_ERROR:
                return error.code, error.read()
            last_error = error
        except (urllib.error.URLError, TimeoutError) as error:
            last_error = error
        if attempt < RETRY_COUNT - 1:
            time.sleep(RETRY_INTERVAL_SECONDS)
    message = f"{url} を取得できません: {last_error}"
    raise RuntimeError(message)


def published(version: str) -> bool:
    """npm の registry にそのバージョンが公開されているかを返却する。"""
    status, body = http_status(f"{REGISTRY}/{version}")
    if status == http.HTTPStatus.NOT_FOUND:
        return False
    if status != http.HTTPStatus.OK:
        message = f"{REGISTRY}/{version} が {status} を返却しました"
        raise RuntimeError(message)
    document = cast("object", json.loads(body))
    return (
        isinstance(document, dict) and cast("dict[str, object]", document).get("version") == version
    )


def tracked_files(root: Path) -> list[Path]:
    """書き換える対象の候補（Git が追跡しているファイル）を返却する。取得できなければ `RuntimeError`。"""
    listing = run([GIT, "-C", str(root), "ls-files", "-z"])
    if listing.returncode != 0:
        message = f"Git が追跡しているファイルを取得できません: {root}\n{failure_detail(listing)}"
        raise RuntimeError(message)
    files: list[Path] = []
    for name in listing.stdout.split("\0"):
        if not name or name.startswith(EXCLUDED_PREFIXES) or Path(name).name in EXCLUDED_NAMES:
            continue
        path = root / name
        if path.is_file() and not path.is_symlink() and path.stat().st_size <= MAX_FILE_BYTES:
            files.append(path)
    return files


def read_text(path: Path) -> str | None:
    """テキストのファイルの本文を返却する（バイナリのファイルは None）。"""
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return None


def has_integrity(text: str) -> bool:
    """本文に、integrity の値を持つ mdmark の配布物の参照があるかを返却する。"""
    return INTEGRITY_REF.search(text) is not None


def rewrite(path: Path, text: str, version: str, *, keep_dist: bool) -> str:
    """1 ファイルの mdmark の参照を、そのバージョンの参照へ書き換えた本文を返却する。"""
    # integrity の値を持つファイルの配布物の URL は、値と一致しなくなるため書き換えない
    if not keep_dist:
        text = CDN_DIST.sub(f"https://cdn.jsdelivr.net/npm/{PACKAGE}@{version}/dist/", text)
    text = CDN_GH_OTHER.sub(f"https://cdn.jsdelivr.net/gh/shuhei1101/mdmark@v{version}/", text)
    text = RAW.sub(f"https://raw.githubusercontent.com/shuhei1101/mdmark/v{version}/", text)
    text = GITHUB_REF.sub(f"github:shuhei1101/mdmark#v{version}", text)
    # 手元のバージョンは mdmark の設定ファイルのみで書き換える
    if path.name == "mdmark.config.yaml":
        text = CONFIG_VERSION.sub(lambda m: f"{m.group(1)}{m.group(2)}v{version}{m.group(2)}", text)
    return text


def plan(root: Path, version: str) -> dict[Path, tuple[str, str]]:
    """書き換えるファイルごとに、今の本文と書き換えた本文を返却する。"""
    changes: dict[Path, tuple[str, str]] = {}
    for path in tracked_files(root):
        before = read_text(path)
        if before is None:
            continue
        after = rewrite(path, before, version, keep_dist=has_integrity(before))
        if after != before:
            changes[path] = (before, after)
    ini = root / COMPLIANCE_FILE
    before = ini.read_text(encoding="utf-8") if ini.exists() else ""
    after = f"v{version}\n"
    if before != after:
        changes[ini] = (before, after)
    return changes


def unified_diff(root: Path, path: Path, before: str, after: str) -> str:
    """1 ファイルの差分を、見出しを対象のパスにして返却する。"""
    rel = str(path.relative_to(root))
    return "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=rel if before else "/dev/null",
            tofile=rel,
        )
    )


def remaining(root: Path, version: str) -> list[str]:
    """そのバージョン以外を指す mdmark の参照の行と、develop を既定にする mdmark の URL の行を返却する。"""
    found: list[str] = []
    for path in tracked_files(root):
        text = read_text(path)
        if text is None:
            continue
        keep_dist = has_integrity(text)
        for no, line in enumerate(text.splitlines(), 1):
            before = line + "\n"
            after = rewrite(path, before, version, keep_dist=keep_dist)
            if after != before or DEVELOP_LITERAL.search(line):
                found.append(f"{path.relative_to(root)}:{no}: {line.strip()[:MAX_LINE_CHARS]}")
    return found


def pinned(root: Path, version: str) -> list[str]:
    """書き換えの対象外の参照（commit の ID を指す参照と、integrity の値を持つファイルの配布物の URL）を返却する。"""
    current = f"https://cdn.jsdelivr.net/npm/{PACKAGE}@{version}/dist/"
    found: list[str] = []
    for path in tracked_files(root):
        text = read_text(path)
        if text is None:
            continue
        keep_dist = has_integrity(text)
        for no, line in enumerate(text.splitlines(), 1):
            refs = [m.group() for m in COMMIT_REF.finditer(line)]
            # そのバージョンを指す配布物の URL は、判断が要らないため除外する
            if keep_dist:
                refs += [m.group() for m in CDN_DIST.finditer(line) if m.group() != current]
            found.extend(f"{path.relative_to(root)}:{no}: {ref}" for ref in refs)
    return found
