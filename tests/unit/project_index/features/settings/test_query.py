from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from project_index.features.settings.query import (
    UNKNOWN_KEY_REASON,
    _timeout_violations,
    load_terminal_config,
    log_unknown_keys,
    read_settings_file,
    unknown_key_warnings,
    unknown_top_level_keys,
    validate_terminal_config,
)
from project_index.features.settings.types import TerminalConfig, TerminalConfigInvalidError
from project_index.shared.settings import load_settings
from project_index.shared.timeouts import Timeouts

if TYPE_CHECKING:
    from collections.abc import Callable


REPO_ROOT = Path(__file__).parents[5]


def _repo_text(name: str) -> str:
    """リポジトリの直下からのパスのファイルの本文を返却する。"""
    return (REPO_ROOT / name).read_text(encoding="utf-8")


def test_load_terminal_config(tmp_path: Path) -> None:
    """既定値を埋める（正常系）。"""
    # 準備
    path = tmp_path / "settings.yaml"
    path.write_text(
        'version: "1"\nclone: /tmp/clone\nsources:\n  - config: /tmp/a/project-index.yaml\n',
        encoding="utf-8",
    )
    # 実行
    result = load_terminal_config(path, settings=load_settings())
    # 検証
    assert result.port == 8786
    assert result.bind == "127.0.0.1"
    assert result.sources[0].config == ["/tmp/a/project-index.yaml"]
    assert result.log_dir == result.state_dir / "logs"
    assert result.snapshot_max_gb == 10
    assert result.snapshot_retention_days == 7
    assert result.snapshot_keep == 20
    assert result.cache_max_gb == 2
    assert result.parse_store_max_gb == 5


def test_load_terminal_config_when_mdmark_ref_omitted(tmp_path: Path) -> None:
    """省いた mdmark の参照の既定値が、既定値を記載したほかのファイルと一致する（正常系）。"""
    # 準備
    path = tmp_path / "settings.yaml"
    path.write_text('version: "1"\nclone: /tmp/clone\n', encoding="utf-8")
    version = _repo_text("mdmark-version.ini")
    schema = _repo_text("src/project_index/schemas/settings.schema.yaml")
    skill = _repo_text("plugins/project-index/skills/global-setup/SKILL.md")
    flow = _repo_text("docs/agent-flow/skill-global-setup.yaml")
    settings_doc = _repo_text("docs/config/CFG-1.yaml")
    setup_guide = _repo_text("docs/guide/導入/guide-setup-install.yaml")
    # 実行
    ref = load_terminal_config(path, settings=load_settings()).mdmark_ref
    # 検証
    assert version.splitlines()[0] == ref
    assert f"commit の SHA）。既定は `{ref}`。" in schema
    assert f"端末の設定の `mdmark_ref`。無ければ `{ref}`。" in skill
    assert f"端末の設定の `mdmark_ref`。無ければ `{ref}`。" in flow
    assert f"    default: {ref}\n    allowed: ブランチ・`v{{MAJOR}}" in settings_doc
    assert f"既定のバージョンは `{ref}` で、端末の設定にある `mdmark_ref` で" in setup_guide
    assert f"/mdmark/tar.gz/{ref}\n" in setup_guide


def test_load_terminal_config_when_snapshot_limits_set(tmp_path: Path) -> None:
    """リビジョンの書き出しの上限を読み込む（正常系）。"""
    # 準備
    path = tmp_path / "settings.yaml"
    path.write_text(
        'version: "1"\nclone: /tmp/clone\n'
        "snapshot_max_gb: 2.5\nsnapshot_retention_days: 3\nsnapshot_keep: 5\n",
        encoding="utf-8",
    )
    # 実行
    result = load_terminal_config(path, settings=load_settings())
    # 検証
    assert result.snapshot_max_gb == 2.5
    assert result.snapshot_retention_days == 3
    assert result.snapshot_keep == 5
    assert not {"snapshot_max_gb", "snapshot_retention_days", "snapshot_keep"} & set(
        result.unknown_keys
    )


def test_load_terminal_config_when_cache_limit_set(tmp_path: Path) -> None:
    """キャッシュのメモリの上限を読み込む（正常系）。"""
    # 準備
    path = tmp_path / "settings.yaml"
    path.write_text('version: "1"\nclone: /tmp/clone\ncache_max_gb: 0.5\n', encoding="utf-8")
    # 実行
    result = load_terminal_config(path, settings=load_settings())
    # 検証
    assert result.cache_max_gb == 0.5
    assert "cache_max_gb" not in result.unknown_keys


def test_load_terminal_config_when_cache_limit_invalid(tmp_path: Path) -> None:
    """0 以下のキャッシュのメモリの上限を断る（異常系）。"""
    # 準備
    path = tmp_path / "settings.yaml"
    path.write_text('version: "1"\nclone: /tmp/clone\ncache_max_gb: 0\n', encoding="utf-8")
    # 実行・検証
    with pytest.raises(TerminalConfigInvalidError) as exc_info:
        load_terminal_config(path, settings=load_settings())
    assert [v.path for v in exc_info.value.violations] == ["cache_max_gb"]


def test_load_terminal_config_when_parse_store_limit_set(tmp_path: Path) -> None:
    """解析結果の保存先の容量の上限を読み込む（正常系）。"""
    # 準備
    path = tmp_path / "settings.yaml"
    path.write_text('version: "1"\nclone: /tmp/clone\nparse_store_max_gb: 0.5\n', encoding="utf-8")
    # 実行
    result = load_terminal_config(path, settings=load_settings())
    # 検証
    assert result.parse_store_max_gb == 0.5
    assert "parse_store_max_gb" not in result.unknown_keys


def test_load_terminal_config_when_parse_store_limit_invalid(tmp_path: Path) -> None:
    """0 以下の容量の上限を断る（異常系）。"""
    # 準備
    path = tmp_path / "settings.yaml"
    path.write_text('version: "1"\nclone: /tmp/clone\nparse_store_max_gb: 0\n', encoding="utf-8")
    # 実行・検証
    with pytest.raises(TerminalConfigInvalidError) as exc_info:
        load_terminal_config(path, settings=load_settings())
    assert [v.path for v in exc_info.value.violations] == ["parse_store_max_gb"]


def test_load_terminal_config_when_state_dir_env_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """状態の置き場を環境変数で決める（正常系）。"""
    # 準備
    path = tmp_path / "settings.yaml"
    path.write_text(
        'version: "1"\nclone: /tmp/clone\nstate_dir: /tmp/a\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("PROJECT_INDEX_STATE_DIR", "/tmp/b")
    # 実行
    result = load_terminal_config(path, settings=load_settings())
    # 検証
    assert result.state_dir == Path("/tmp/b")
    assert result.log_dir == Path("/tmp/b/logs")


def test_load_terminal_config_when_missing(tmp_path: Path) -> None:
    """ファイルが無い（異常系）。"""
    # 準備
    path = tmp_path / "none.yaml"
    # 実行・検証
    with pytest.raises(TerminalConfigInvalidError) as exc_info:
        load_terminal_config(path, settings=load_settings())
    assert str(path) in exc_info.value.message


def test_load_terminal_config_when_yaml_broken(tmp_path: Path) -> None:
    """YAML として読めない（異常系）。"""
    # 準備
    path = tmp_path / "settings.yaml"
    path.write_text("sources: [\n", encoding="utf-8")
    # 実行・検証
    with pytest.raises(TerminalConfigInvalidError) as exc_info:
        load_terminal_config(path, settings=load_settings())
    assert len(exc_info.value.violations) == 1
    assert exc_info.value.violations[0].rule.count(":") >= 1


def test_load_terminal_config_when_schema_invalid(tmp_path: Path) -> None:
    """違反を全て集める（異常系）。"""
    # 準備
    path = tmp_path / "settings.yaml"
    path.write_text(
        'version: "1"\nclone: /tmp/clone\nport: abc\nsources:\n  - id: a\n',
        encoding="utf-8",
    )
    # 実行・検証
    with pytest.raises(TerminalConfigInvalidError) as exc_info:
        load_terminal_config(path, settings=load_settings())
    assert sorted(v.path for v in exc_info.value.violations) == ["port", "sources[0].config"]


def _valid_settings() -> dict[str, object]:
    """必須のキーだけを持つ端末の設定の値を返す。"""
    return {
        "version": "2",
        "clone": "/tmp/clone",
        "sources": [{"config": "/tmp/a/project-index.yaml"}],
    }


def test_validate_terminal_config() -> None:
    """違反が無い（正常系）。"""
    # 準備
    value = _valid_settings()
    # 実行
    result = validate_terminal_config(value)
    # 検証
    assert result == []


def test_validate_terminal_config_when_duplicate_id() -> None:
    """行の ID が重なる（正常系）。"""
    # 準備
    value = _valid_settings()
    value["sources"] = [
        {"id": "a", "config": "/tmp/a/project-index.yaml"},
        {"id": "a", "config": "/tmp/b/project-index.yaml"},
    ]
    # 実行
    result = validate_terminal_config(value)
    # 検証
    assert [v.path for v in result] == ["sources[1].id"]
    assert [v.rule for v in result] == ["a は既に使用されています"]


def test_validate_terminal_config_when_empty_glob() -> None:
    """空の glob（正常系）。"""
    # 準備
    value = _valid_settings()
    value["sources"] = [{"config": "/tmp/a/project-index.yaml", "scope": {"read": [""]}}]
    # 実行
    result = validate_terminal_config(value)
    # 検証
    assert [v.path for v in result] == ["sources[0].scope.read[0]"]
    assert [v.rule for v in result] == ["空の文字列は記載できません"]


def test_validate_terminal_config_when_snapshot_limit_invalid() -> None:
    """リビジョンの書き出しの上限が範囲外（異常系）。"""
    # 準備
    value = _valid_settings()
    value["snapshot_max_gb"] = 0
    value["snapshot_retention_days"] = 0
    value["snapshot_keep"] = 0
    # 実行
    result = validate_terminal_config(value)
    # 検証
    assert sorted(v.path for v in result) == [
        "snapshot_keep",
        "snapshot_max_gb",
        "snapshot_retention_days",
    ]


def test_validate_terminal_config_when_newer_version() -> None:
    """新しいバージョンの設定（正常系）。"""
    # 準備
    value = _valid_settings()
    value["version"] = "3"
    # 実行
    result = validate_terminal_config(value)
    # 検証
    assert [v.path for v in result] == ["version"]


def test_load_terminal_config_when_text_given(tmp_path: Path) -> None:
    """渡した本文から端末の設定を作る（正常系）。"""
    # 準備
    path = tmp_path / "settings.yaml"
    path.write_text(
        'version: "1"\nclone: /tmp/clone\nsources:\n  - config: /tmp/a/project-index.yaml\n',
        encoding="utf-8",
    )
    text = 'version: "1"\nclone: /tmp/clone\nsources:\n  - config: /tmp/b/project-index.yaml\n'
    # 実行
    result = load_terminal_config(path, settings=load_settings(), text=text)
    # 検証
    assert result.sources[0].config == ["/tmp/b/project-index.yaml"]
    assert result.file == path


def test_read_settings_file(tmp_path: Path) -> None:
    """本文と内容のバージョンを返す（正常系）。"""
    # 準備
    path = tmp_path / "settings.yaml"
    path.write_text('version: "1"\nclone: /tmp/clone\n', encoding="utf-8")
    # 実行
    first = read_settings_file(path)
    path.write_text('version: "1"\nclone: /tmp/clone\n# memo\n', encoding="utf-8")
    second = read_settings_file(path)
    # 検証
    assert first == ('version: "1"\nclone: /tmp/clone\n', "fd1feb")
    assert second == ('version: "1"\nclone: /tmp/clone\n# memo\n', "c0892c")


def test_read_settings_file_when_missing(tmp_path: Path) -> None:
    """ファイルが無い（異常系）。"""
    # 準備
    path = tmp_path / "missing.yaml"
    # 実行・検証
    with pytest.raises(FileNotFoundError, match=r"missing\.yaml"):
        read_settings_file(path)


def test_load_terminal_config_when_unknown_top_level_key(tmp_path: Path) -> None:
    """最上位の知らないキーを読み飛ばす（正常系）。"""
    # 準備
    path = tmp_path / "settings.yaml"
    path.write_text(
        'version: "1"\nclone: /tmp/clone\nmindstella:\n  threads: 3\nprot: 9000\n',
        encoding="utf-8",
    )
    # 実行
    result = load_terminal_config(path, settings=load_settings())
    # 検証
    assert result.unknown_keys == ["mindstella", "prot"]
    assert result.port == 8786


def test_load_terminal_config_when_unknown_row_key(tmp_path: Path) -> None:
    """行の知らないキーは今どおり違反（異常系）。"""
    # 準備
    path = tmp_path / "settings.yaml"
    path.write_text(
        'version: "1"\nclone: /tmp/clone\nsources:\n'
        "  - config: /tmp/a/project-index.yaml\n    enable: false\n",
        encoding="utf-8",
    )
    # 実行・検証
    with pytest.raises(TerminalConfigInvalidError) as exc_info:
        load_terminal_config(path, settings=load_settings())
    assert [v.path for v in exc_info.value.violations] == ["sources[0].enable"]


def test_validate_terminal_config_when_unknown_top_level_key() -> None:
    """最上位の知らないキーは違反にしない（正常系）。"""
    # 準備
    value = _valid_settings()
    value["mindstella"] = {"threads": 3}
    # 実行
    result = validate_terminal_config(value)
    # 検証
    assert result == []


def test_unknown_top_level_keys() -> None:
    """知らないキーをファイルの順に返す（正常系）。"""
    # 準備
    value = {"version": "1", "mindstella": {"threads": 3}, "clone": "/c", "prot": 9000}
    # 実行
    result = unknown_top_level_keys(value)
    # 検証
    assert result == ["mindstella", "prot"]


def test_unknown_top_level_keys_when_none() -> None:
    """知らないキーが無い（正常系）。"""
    # 準備
    value: dict[str, object] = {"version": "1", "clone": "/c", "sources": []}
    # 実行
    result = unknown_top_level_keys(value)
    # 検証
    assert result == []


def test_unknown_key_warnings(make_terminal_config: Callable[..., TerminalConfig]) -> None:
    """キーごとの警告（正常系）。"""
    # 準備
    config = make_terminal_config(unknown_keys=["mindstella"])
    empty = make_terminal_config()
    # 実行
    result = unknown_key_warnings(config)
    # 検証
    assert [(w.path, w.reason) for w in result] == [("mindstella", UNKNOWN_KEY_REASON)]
    assert unknown_key_warnings(empty) == []


def test_log_unknown_keys(
    make_terminal_config: Callable[..., TerminalConfig], caplog: pytest.LogCaptureFixture
) -> None:
    """知らないキーを警告のログに書く（正常系）。"""
    # 準備
    config = make_terminal_config(unknown_keys=["mindstella", "prot"])
    empty = make_terminal_config()
    caplog.set_level(logging.WARNING)
    # 実行
    log_unknown_keys(config)
    log_unknown_keys(empty)
    # 検証
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert str(config.file) in warnings[0].getMessage()
    assert "mindstella, prot" in warnings[0].getMessage()


def test_load_terminal_config_when_unknown_key_like_port(tmp_path: Path) -> None:
    """打ち間違いのキーの値を使わない（正常系）。"""
    # 準備
    path = tmp_path / "settings.yaml"
    path.write_text('version: "1"\nclone: /tmp/clone\nprot: 9000\n', encoding="utf-8")
    # 実行
    result = load_terminal_config(path, settings=load_settings())
    # 検証
    assert result.listen_port == 8786


def test_load_terminal_config_when_env_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """環境変数が本文より優先（正常系）。"""
    # 準備
    path = tmp_path / "settings.yaml"
    path.write_text(
        'version: "1"\nclone: /tmp/clone\nport: 9000\nlog_level: ERROR\n', encoding="utf-8"
    )
    monkeypatch.setenv("PROJECT_INDEX_PORT", "9100")
    monkeypatch.setenv("PROJECT_INDEX_LOG_LEVEL", "WARNING")
    # 実行
    result = load_terminal_config(path, settings=load_settings())
    # 検証
    assert result.listen_port == 9100
    assert result.port == 9000
    assert result.log_level == "WARNING"


def test_load_terminal_config_when_log_level_invalid(tmp_path: Path) -> None:
    """本文のログのレベルの違反（異常系）。"""
    # 準備
    path = tmp_path / "settings.yaml"
    path.write_text('version: "1"\nclone: /tmp/clone\nlog_level: VERBOSE\n', encoding="utf-8")
    # 実行・検証
    with pytest.raises(TerminalConfigInvalidError) as exc_info:
        load_terminal_config(path, settings=load_settings())
    assert [v.path for v in exc_info.value.violations] == ["log_level"]


def test_load_terminal_config_when_port_env_invalid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ポートの環境変数の違反（異常系）。"""
    # 準備
    path = tmp_path / "settings.yaml"
    path.write_text('version: "1"\nclone: /tmp/clone\n', encoding="utf-8")
    settings = load_settings()
    monkeypatch.setenv("PROJECT_INDEX_PORT", "abc")
    # 実行・検証
    with pytest.raises(TerminalConfigInvalidError) as exc_info:
        load_terminal_config(path, settings=settings)
    assert exc_info.value.message == "PROJECT_INDEX_PORT: 1〜65535 の整数にしてください（abc）"


def test_load_terminal_config_when_timeouts_set(tmp_path: Path) -> None:
    """記載した上限のみを変える（正常系）。"""
    # 準備
    path = tmp_path / "settings.yaml"
    path.write_text('version: "2"\nclone: /tmp/clone\ntimeouts: {git_sec: 90}\n', encoding="utf-8")
    # 実行
    result = load_terminal_config(path, settings=load_settings())
    # 検証
    assert result.timeouts == Timeouts(git_sec=90)
    assert result.unknown_keys == []


@pytest.mark.parametrize(
    ("timeouts", "path_of_violation"),
    [
        pytest.param("{git_sec: 0}", "timeouts.git_sec", id="out_of_range"),
        pytest.param("{unknown_sec: 1}", "timeouts.unknown_sec", id="unknown_key"),
    ],
)
def test_load_terminal_config_when_timeouts_invalid(
    tmp_path: Path, timeouts: str, path_of_violation: str
) -> None:
    """範囲外の値と知らないキー（異常系）。"""
    # 準備
    path = tmp_path / "settings.yaml"
    path.write_text(f'version: "2"\nclone: /tmp/clone\ntimeouts: {timeouts}\n', encoding="utf-8")
    # 実行・検証
    with pytest.raises(TerminalConfigInvalidError) as exc_info:
        load_terminal_config(path, settings=load_settings())
    assert [v.path for v in exc_info.value.violations] == [path_of_violation]


@pytest.mark.parametrize(
    "timeouts",
    [
        pytest.param(Timeouts(), id="default"),
        pytest.param(
            Timeouts(docs_mcp_response_sec=48, docs_mcp_write_deadline_sec=32, source_load_sec=22),
            id="boundary",
        ),
    ],
)
def test_timeout_violations(timeouts: Timeouts) -> None:
    """既定値と境界の値は違反しない（正常系）。"""
    # 実行
    result = _timeout_violations(timeouts)
    # 検証
    assert result == []


def test_timeout_violations_when_exceeded() -> None:
    """範囲を超えたキーを全て返却する（異常系）。"""
    # 準備
    value = _valid_settings()
    value["timeouts"] = {"docs_mcp_response_sec": 48, "write_api_response_sec": 30}
    # 実行
    result = validate_terminal_config(value)
    # 検証
    assert [v.path for v in result] == [
        "timeouts.docs_mcp_write_deadline_sec",
        "timeouts.source_load_sec",
        "timeouts.write_api_write_deadline_sec",
    ]
    assert [v.rule for v in result] == [
        "60 秒は、timeouts.docs_mcp_response_sec（48 秒）から求めた上限の 32 秒を超えています",
        "50 秒は、timeouts.docs_mcp_response_sec（48 秒）から求めた上限の 22 秒を超えています",
        "32 秒は、timeouts.write_api_response_sec（30 秒）から求めた上限の 14 秒を超えています",
    ]
