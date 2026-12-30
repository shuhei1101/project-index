import asyncio
import dataclasses
import logging
import re
import threading
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

from mcp.types import CallToolResult, TextContent

from project_index.features.search.exclusion import search_exclude_violations
from project_index.features.search.types import SearchRequest, SearchResult
from project_index.features.sources.registry import SourceRegistry
from project_index.features.write.locks import WriteGates, WriteLockKeys
from project_index.features.write.types import WriteRequest, WriteResult
from project_index.integrations.git import GitError
from project_index.main import build_handlers
from project_index.server.mcp import docs as docs_module
from project_index.server.mcp import docs_tools as docs_tools_module
from project_index.server.mcp.docs import INSTRUCTIONS_MAX_CHARS, DocsMCPServer, build_docs_mcp
from project_index.server.mcp.docs_tools import DOCS_TOOLS
from project_index.server.mcp.result import DOCS_INSTRUCTIONS_PROMPT_ID, tool_prompt_id
from project_index.shared.deadline import (
    Deadline,
    RequestLimits,
    current_request_limits,
    request_limits,
    start_deadline,
)
from project_index.shared.errors import (
    SourceNotWritableError,
    UnknownKindError,
    WorktreeLoadingError,
)
from project_index.shared.runtime import DOCS_WORKERS
from project_index.shared.settings import load_settings

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    import pytest
    from mcp.types import Tool

    from project_index.features.access.types import Target
    from project_index.features.prompt_doc.runtime import PromptSet
    from project_index.features.settings.types import SourceEntry, TerminalConfig
    from project_index.features.sources.types import ServedSource, SourceConfig
    from project_index.server.deps import Handlers
    from project_index.shared.deadline import CallLimits
    from project_index.shared.json_types import YamlObject
    from tests.unit.project_index.conftest import FakeRegistry


def test_build_docs_mcp(make_mcp_handlers: Callable[..., Handlers]) -> None:
    """ツールと注釈（正常系）。"""
    # 準備
    mcp = build_docs_mcp(make_mcp_handlers())
    # 実行
    tools = asyncio.run(mcp.list_tools())
    # 検証
    by_name = {tool.name: tool for tool in tools}
    assert [tool.name for tool in tools] == [row.name for row in DOCS_TOOLS]
    assert by_name["delete_docs"].annotations is not None
    assert by_name["delete_docs"].annotations.destructive_hint is True
    assert by_name["search_docs"].annotations is not None
    assert by_name["search_docs"].annotations.read_only_hint is True
    assert by_name["list_match_words"].annotations is not None
    assert by_name["list_match_words"].annotations.read_only_hint is True


def test_build_docs_mcp_when_instructions(
    make_mcp_handlers: Callable[..., Handlers], bundled_prompts: PromptSet
) -> None:
    """instructions をプロンプトの YAML から描画する（正常系）。"""
    from mcp import Client

    # 準備
    mcp = build_docs_mcp(make_mcp_handlers())

    async def _initialize() -> str | None:
        async with Client(mcp, mode="legacy") as client:
            return client.instructions

    # 実行
    result = asyncio.run(_initialize())
    # 検証
    assert result is not None
    assert result == bundled_prompts.render(
        DOCS_INSTRUCTIONS_PROMPT_ID, {"sources": [], "omitted": 0}
    )
    assert "grep" in result
    assert "action:" in result
    assert "topic:" in result
    assert "tool:" in result


def test_build_docs_mcp_when_call(
    make_mcp_handlers: Callable[..., Handlers], monkeypatch: pytest.MonkeyPatch
) -> None:
    """サービスへの受け渡し（正常系）。"""
    # 準備
    received: list[SearchRequest] = []

    def fake_search_docs(request: SearchRequest, **kwargs: object) -> SearchResult:
        received.append(request)
        return SearchResult(total_count=0, returned=0, view="summary")

    monkeypatch.setattr(docs_tools_module, "search_docs", fake_search_docs)
    mcp = build_docs_mcp(make_mcp_handlers())
    # 実行
    result = asyncio.run(mcp.call_tool("search_docs", {"source": "sample", "format": "json"}))
    # 検証
    assert isinstance(result, CallToolResult)
    assert received[0].source == "sample"
    assert result.is_error is False
    assert result.structured_content is not None


def test_build_docs_mcp_when_foreground(
    make_mcp_handlers: Callable[..., Handlers], monkeypatch: pytest.MonkeyPatch
) -> None:
    """サービスの処理の間だけ要求の応答中になる（正常系）。"""
    # 準備
    handlers = make_mcp_handlers()
    seen: list[bool] = []

    def fake_search_docs(request: SearchRequest, **kwargs: object) -> SearchResult:
        seen.append(handlers.gate.active)
        return SearchResult(total_count=0, returned=0, view="summary")

    monkeypatch.setattr(docs_tools_module, "search_docs", fake_search_docs)
    mcp = build_docs_mcp(handlers)
    # 実行
    asyncio.run(mcp.call_tool("search_docs", {"source": "sample", "format": "json"}))
    # 検証
    assert seen == [True]
    assert handlers.gate.active is False


def _fixed_lock_keys(_request: WriteRequest, **_kwargs: object) -> WriteLockKeys:
    """書き込みの排他のキーの解決の偽物（配信元 sample だけを握る）。"""
    return WriteLockKeys(repo=None, source_id="sample")


def test_build_docs_mcp_when_error(
    make_mcp_handlers: Callable[..., Handlers], monkeypatch: pytest.MonkeyPatch
) -> None:
    """エラーの変換（正常系）。"""

    # 準備
    def failing_write_docs(*args: object, **kwargs: object) -> WriteResult:
        raise UnknownKindError(message="種類がありません", kinds=["rules"])

    monkeypatch.setattr(docs_tools_module, "write_docs", failing_write_docs)
    monkeypatch.setattr(docs_tools_module, "write_lock_keys", _fixed_lock_keys)
    mcp = build_docs_mcp(make_mcp_handlers())
    arguments: YamlObject = {"operations": [{"op": "create", "kind": "x", "data": {}}]}
    # 実行
    result = asyncio.run(mcp.call_tool("write_docs", arguments))
    # 検証
    assert isinstance(result, CallToolResult)
    assert result.is_error is True
    assert isinstance(result.content[0], TextContent)
    assert "UnknownKindError" in result.content[0].text


def test_build_docs_mcp_when_descriptions(
    make_mcp_handlers: Callable[..., Handlers], bundled_prompts: PromptSet
) -> None:
    """ツールの説明をプロンプトの YAML から描画する（正常系）。"""
    # 準備
    mcp = build_docs_mcp(make_mcp_handlers())
    # 実行
    tools = asyncio.run(mcp.list_tools())
    # 検証
    by_name = {tool.name: tool for tool in tools}
    assert {name: tool.description for name, tool in by_name.items()} == {
        name: bundled_prompts.render(tool_prompt_id("project-index", name))
        for name in [row.name for row in DOCS_TOOLS]
    }
    search_description = by_name["search_docs"].description or ""
    for word in (
        "not",
        "glob",
        "@matches",
        "sections",
        "lines",
        "describe(source, kind)",
        "group_by: tags",
    ):
        assert word in search_description
    assert "contains" in (by_name["list_changes"].description or "")
    assert "describe(source, kind)" in (by_name["write_docs"].description or "")
    assert "implements" in (by_name["trace_related"].description or "")
    search_properties = by_name["search_docs"].input_schema["properties"]
    changes_properties = by_name["list_changes"].input_schema["properties"]
    assert "description" in search_properties["sections"]
    assert "description" in search_properties["lines"]
    assert "description" in changes_properties["contains"]


def test_build_docs_mcp_when_loading(
    make_source_dir: Callable[..., Path],
    make_terminal_config: Callable[..., TerminalConfig],
    make_entry: Callable[..., SourceEntry],
) -> None:
    """ツールの呼び出しは読み込みを待ち、スレッドを持たない（正常系）。"""
    # 準備
    config = make_source_dir("sample")
    terminal = make_terminal_config(sources=[make_entry(str(config), source_id="sample")])
    registry = SourceRegistry(loading=True, exclusion_check=search_exclude_violations)
    handlers = dataclasses.replace(build_handlers(terminal, load_settings()), registry=registry)
    mcp = build_docs_mcp(handlers)
    observed: dict[str, object] = {}

    async def scenario() -> list[object]:
        calls = [
            asyncio.ensure_future(
                mcp.call_tool(
                    "search_docs",
                    {"source": "sample", "format": "json", "cwd": str(config.parent)},
                )
            )
            for _ in range(13)
        ]
        observed["tools"] = await asyncio.wait_for(mcp.list_tools(), timeout=10)
        await asyncio.sleep(0.1)
        observed["done_before"] = [call.done() for call in calls]
        observed["executor_threads"] = [
            thread.name for thread in threading.enumerate() if thread.name.startswith("asyncio_")
        ]
        await asyncio.to_thread(registry.reload, terminal)
        return await asyncio.wait_for(asyncio.gather(*calls), timeout=30)

    # 実行
    results = asyncio.run(scenario())
    # 検証
    assert {tool.name for tool in cast("list[Tool]", observed["tools"])} == {
        row.name for row in DOCS_TOOLS
    }
    assert observed["done_before"] == [False] * 13
    assert observed["executor_threads"] == []
    assert len(results) == 13
    assert all(isinstance(result, CallToolResult) and not result.is_error for result in results)


def _counter(*values: str) -> Callable[[], str]:
    """呼ぶたびに `values` を順に返す描画の関数を返す。"""
    pending = list(values)

    def _next() -> str:
        return pending.pop(0)

    return _next


def test_docs_mcp_server_when_initialize() -> None:
    """`initialize` のたびに描き直す（正常系）。"""
    from mcp import Client

    # 準備
    mcp = DocsMCPServer("project-index", instructions=_counter("v1", "v2", "v3"))

    async def _initialize() -> tuple[str | None, list[str]]:
        async with Client(mcp, mode="legacy") as client:
            tools = [tool.name for tool in (await client.list_tools()).tools]
            return client.instructions, tools

    # 実行
    first, first_tools = asyncio.run(_initialize())
    second, second_tools = asyncio.run(_initialize())
    # 検証
    assert first == "v2"
    assert second == "v3"
    assert first_tools == second_tools


def test_docs_mcp_server_when_discover() -> None:
    """`server/discover` のたびに描き直す（正常系）。"""
    from mcp import Client

    # 準備
    mcp = DocsMCPServer("project-index", instructions=_counter("v1", "v2", "v3"))

    async def _discover() -> tuple[str | None, str]:
        async with Client(mcp) as client:
            return client.instructions, client.protocol_version

    # 実行
    first, first_version = asyncio.run(_discover())
    second, _ = asyncio.run(_discover())
    # 検証
    assert first_version == "2026-07-28"
    assert first == "v2"
    assert second == "v3"


def _guided_registry(
    make_registry: Callable[..., FakeRegistry],
    make_served_source: Callable[..., ServedSource],
    make_source_config: Callable[..., SourceConfig],
    monkeypatch: pytest.MonkeyPatch,
    guides: list[tuple[str, list[str]]],
) -> tuple[FakeRegistry, list[list[str]]]:
    """`(ID, when)` の配信元を並べた配信元の一覧の偽物と、裏の確認を依頼された ID の記録を返す。"""
    sources = [
        make_served_source(id=source_id, config=make_source_config(when=when))
        for source_id, when in guides
    ]
    registry = make_registry(*sources)
    requested: list[list[str]] = []

    def fake_refresh_later(source_ids: Sequence[str]) -> list[threading.Thread]:
        requested.append(list(source_ids))
        return []

    monkeypatch.setattr(registry, "refresh_later", fake_refresh_later)
    return registry, requested


def test_docs_instructions(
    make_mcp_handlers: Callable[..., Handlers],
    make_registry: Callable[..., FakeRegistry],
    make_served_source: Callable[..., ServedSource],
    make_source_config: Callable[..., SourceConfig],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """使う場面を持つ配信元を端末の設定の順に並べる（正常系）。"""
    # 準備
    registry, requested = _guided_registry(
        make_registry,
        make_served_source,
        make_source_config,
        monkeypatch,
        [
            ("other", ["別の配信元を引くとき"]),
            ("sample", ["規約を確かめるとき", "設計書を書く前"]),
            ("old", []),
        ],
    )
    handlers = make_mcp_handlers(registry=registry)
    # 実行
    text = docs_module._docs_instructions(handlers)
    # 検証
    assert "`other`: 別の配信元を引くとき" in text
    assert "`sample`: 規約を確かめるとき" in text
    assert text.index("`other`") < text.index("`sample`")
    assert "設計書を書く前" not in text
    assert "`old`" not in text
    assert requested == [["other", "sample"]]


def test_docs_instructions_when_exceeds_limit(
    make_mcp_handlers: Callable[..., Handlers],
    make_registry: Callable[..., FakeRegistry],
    make_served_source: Callable[..., ServedSource],
    make_source_config: Callable[..., SourceConfig],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """上限を超える配信元を末尾から除く（正常系）。"""
    # 準備
    guides = [(f"src{index:02d}", ["あ" * 200]) for index in range(1, 31)]
    registry, _ = _guided_registry(
        make_registry, make_served_source, make_source_config, monkeypatch, guides
    )
    handlers = make_mcp_handlers(registry=registry)
    # 実行
    text = docs_module._docs_instructions(handlers)
    # 検証
    listed = re.findall(r"`(src\d{2})`", text)
    assert len(text) <= INSTRUCTIONS_MAX_CHARS
    assert 0 < len(listed) < 30
    assert listed == [f"src{index:02d}" for index in range(1, len(listed) + 1)]
    assert f"{30 - len(listed)} 件" in text
    assert "describe(outside_scope: true)" in text


def test_docs_instructions_when_no_source_guide(
    make_mcp_handlers: Callable[..., Handlers],
    make_registry: Callable[..., FakeRegistry],
    make_served_source: Callable[..., ServedSource],
    make_source_config: Callable[..., SourceConfig],
    bundled_prompts: PromptSet,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """使う場面を持つ配信元が無い（正常系）。"""
    # 準備
    registry, _ = _guided_registry(
        make_registry, make_served_source, make_source_config, monkeypatch, [("old", [])]
    )
    handlers = make_mcp_handlers(registry=registry)
    # 実行
    text = docs_module._docs_instructions(handlers)
    # 検証
    assert text == bundled_prompts.render(
        DOCS_INSTRUCTIONS_PROMPT_ID, {"sources": [], "omitted": 0}
    )


def test_wait_target() -> None:
    """要求ごとの待つ行の決め方（正常系）。"""
    # 準備
    from project_index.features.describe.types import DescribeRequest
    from project_index.features.write.types import WriteRequest

    requests = [
        SearchRequest(source="a"),
        SearchRequest(source=["a", "*"]),
        DescribeRequest(outside_scope=True),
        WriteRequest(cwd="/w/a", operations=[]),
        WriteRequest(worktree="/w/x", cwd="/w/a", operations=[]),
        WriteRequest(worktree="bug/foo", cwd="/w/a", operations=[]),
        WriteRequest(worktree="~nouser_zz/x", cwd="/w/a", operations=[]),
        DescribeRequest(),
    ]
    # 実行
    targets = [docs_module._wait_target(request) for request in requests]
    # 検証
    assert targets == [
        {"ids": ["a"]},
        {"every": True},
        {"every": True},
        {"cwd": "/w/a"},
        {"cwd": "/w/x"},
        {"cwd": "/w/a"},
        {"cwd": "/w/a"},
        {},
    ]


def test_build_docs_mcp_when_unexpected_error(
    make_mcp_handlers: Callable[..., Handlers],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """想定外の例外を isError にする（正常系）。"""

    # 準備
    def failing_search_docs(*args: object, **kwargs: object) -> SearchResult:
        raise GitError(["archive", "abc"], -1, "20 秒を超えたため止めました", timed_out=True)

    monkeypatch.setattr(docs_tools_module, "search_docs", failing_search_docs)
    caplog.set_level(logging.ERROR, logger=docs_tools_module.__name__)
    mcp = build_docs_mcp(make_mcp_handlers())
    # 実行
    result = asyncio.run(mcp.call_tool("search_docs", {"source": "sample"}))
    # 検証
    assert isinstance(result, CallToolResult)
    assert result.is_error is True
    assert isinstance(result.content[0], TextContent)
    assert result.content[0].text.startswith("UnexpectedError: GitError:")
    assert "ツールの処理に失敗した（search_docs）" in caplog.text
    assert "Traceback" in caplog.text


def test_build_docs_mcp_when_limits(
    make_mcp_handlers: Callable[..., Handlers],
    set_timeouts: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """書き込みに呼び出しの期限を渡す（正常系）。"""
    # 準備
    received: list[CallLimits] = []
    request_waits: list[RequestLimits | None] = []

    def recording_write_docs(request: WriteRequest, **kwargs: object) -> WriteResult:
        received.append(cast("CallLimits", kwargs["limits"]))
        request_waits.append(current_request_limits())
        return WriteResult(applied=False, results=[])

    monkeypatch.setattr(docs_tools_module, "write_docs", recording_write_docs)
    monkeypatch.setattr(docs_tools_module, "write_lock_keys", _fixed_lock_keys)
    set_timeouts(docs_mcp_write_deadline_sec=32, docs_mcp_response_sec=48, source_load_sec=20)
    handlers = make_mcp_handlers()
    mcp = build_docs_mcp(handlers)
    arguments: YamlObject = {"operations": [{"op": "create", "kind": "x", "data": {}}]}
    # 実行
    asyncio.run(mcp.call_tool("write_docs", arguments))
    # 検証
    assert received[0].write_deadline.limit_sec == 32
    assert received[0].respond_by.limit_sec == 48
    assert request_waits[0] is not None
    assert request_waits[0].source_load.limit_sec == 20
    assert request_waits[0].respond_by is received[0].respond_by


def test_build_docs_mcp_when_text_file(
    make_mcp_handlers: Callable[..., Handlers], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """書き込みのファイルの指定を、作業場所のファイルの内容にしてサービスを呼ぶ（正常系）。"""
    # 準備
    received: list[WriteRequest] = []

    def recording_write_docs(request: WriteRequest, **kwargs: object) -> WriteResult:
        received.append(request)
        return WriteResult(applied=False, results=[])

    monkeypatch.setattr(docs_tools_module, "write_docs", recording_write_docs)
    monkeypatch.setattr(docs_tools_module, "write_lock_keys", _fixed_lock_keys)
    (tmp_path / "body.md").write_text("本文\n", encoding="utf-8")
    mcp = build_docs_mcp(make_mcp_handlers())
    arguments: YamlObject = {
        "cwd": str(tmp_path),
        "operations": [{"op": "create", "kind": "x", "data": {"@body": {"@file": "body.md"}}}],
    }
    # 実行
    asyncio.run(mcp.call_tool("write_docs", arguments))
    # 検証
    assert received == [
        WriteRequest.model_validate(
            {
                "cwd": str(tmp_path),
                "operations": [{"op": "create", "kind": "x", "data": {"@body": "本文\n"}}],
            }
        )
    ]


def test_build_docs_mcp_when_target_rejected(
    make_mcp_handlers: Callable[..., Handlers], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """書き込む先の判定で断った要求は、指定したファイルを読み込まない（異常系）。"""
    # 準備
    loaded: list[object] = []

    def rejecting(_request: object, **_kwargs: object) -> WriteLockKeys:
        raise SourceNotWritableError(message="書き込めません")

    monkeypatch.setattr(docs_tools_module, "write_lock_keys", rejecting)
    monkeypatch.setattr(docs_tools_module, "load_text_files", loaded.append)
    mcp = build_docs_mcp(make_mcp_handlers())
    arguments: YamlObject = {
        "cwd": str(tmp_path),
        "operations": [{"op": "create", "kind": "x", "data": {"@body": {"@file": "body.md"}}}],
    }
    # 実行
    result = asyncio.run(mcp.call_tool("write_docs", arguments))
    # 検証
    assert isinstance(result, CallToolResult)
    assert isinstance(result.content[0], TextContent)
    assert result.content[0].text.startswith("SourceNotWritableError:")
    assert loaded == []


def _worktree_target(
    tmp_path: Path,
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
) -> Target:
    """ワークツリー x を指す読み書きの場所を作る。"""
    worktree = tmp_path / "clone" / ".claude" / "worktrees" / "x"
    source = make_served_source(id="sample", root=tmp_path / "clone")
    return make_target(source, base=worktree, worktree=worktree)


def _fake_store(*, loaded: bool, release: threading.Event | None = None) -> SimpleNamespace:
    """読み込み済みかを決めた文書のストアの偽物（`load` の呼び出しを記録し、`release` まで止まる）。"""
    calls: list[object] = []
    limits: list[RequestLimits | None] = []

    def load(target: Target) -> None:
        calls.append(target)
        limits.append(current_request_limits())
        if release is not None:
            release.wait(timeout=10)

    return SimpleNamespace(has_worktree=_answer(loaded), load=load, calls=calls, limits=limits)


def _answer(value: bool) -> Callable[[object], bool]:
    """いつも `value` を返す、読み込み済みかの判定の偽物。"""

    def _fixed(target: object) -> bool:
        return value

    return _fixed


def _returning(value: object) -> Callable[..., object]:
    """キーワード引数を受けていつも `value` を返す、場所の解決の偽物。"""

    def _fixed(**kwargs: object) -> object:
        return value

    return _fixed


def test_ensure_worktree(
    tmp_path: Path,
    make_mcp_handlers: Callable[..., Handlers],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """初めての読み込みを待つ（正常系）。"""
    # 準備
    target = _worktree_target(tmp_path, make_served_source, make_target)
    monkeypatch.setattr(docs_module, "resolve_read_targets", _returning([target]), raising=False)
    store = _fake_store(loaded=False)
    handlers = make_mcp_handlers(store=store)
    loads: dict[Path, asyncio.Future[object]] = {}

    async def scenario() -> None:
        await docs_module._ensure_worktree(SearchRequest(source="sample"), handlers, loads)
        await asyncio.sleep(0)

    # 実行
    asyncio.run(scenario())
    # 検証
    assert store.calls == [target]
    assert loads == {}


def test_ensure_worktree_when_foreground(
    tmp_path: Path,
    make_mcp_handlers: Callable[..., Handlers],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """読み込みの間は要求の応答中になる（正常系）。"""
    # 準備
    target = _worktree_target(tmp_path, make_served_source, make_target)
    monkeypatch.setattr(docs_module, "resolve_read_targets", _returning([target]), raising=False)
    store = _fake_store(loaded=False)
    handlers = make_mcp_handlers(store=store)
    seen: list[bool] = []

    def load(_target: Target) -> None:
        seen.append(handlers.gate.active)

    monkeypatch.setattr(store, "load", load)
    # 実行
    asyncio.run(docs_module._ensure_worktree(SearchRequest(source="sample"), handlers, {}))
    # 検証
    assert seen == [True]
    assert handlers.gate.active is False


def test_ensure_worktree_when_loaded(
    tmp_path: Path,
    make_mcp_handlers: Callable[..., Handlers],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """読み込み済みのワークツリーは待たない（正常系）。"""
    # 準備
    target = _worktree_target(tmp_path, make_served_source, make_target)
    monkeypatch.setattr(docs_module, "resolve_read_targets", _returning([target]), raising=False)
    store = _fake_store(loaded=True)
    handlers = make_mcp_handlers(store=store)
    # 実行
    asyncio.run(docs_module._ensure_worktree(SearchRequest(source="sample"), handlers, {}))
    # 検証
    assert store.calls == []


def _short_load() -> RequestLimits:
    """配信元の読み込みの待ちの残りが 1 秒の、要求の待ちの上限を作る。"""
    return RequestLimits(
        source_load=Deadline(limit_sec=1, started=time.monotonic(), key="timeouts.source_load_sec"),
        respond_by=start_deadline("docs_mcp_response_sec"),
    )


def test_ensure_worktree_when_slow(
    tmp_path: Path,
    make_mcp_handlers: Callable[..., Handlers],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """上限までに終わらない読み込み（異常系）。"""
    # 準備
    target = _worktree_target(tmp_path, make_served_source, make_target)
    monkeypatch.setattr(docs_module, "resolve_read_targets", _returning([target]), raising=False)
    release = threading.Event()
    store = _fake_store(loaded=False, release=release)
    handlers = make_mcp_handlers(store=store)
    loads: dict[Path, asyncio.Future[object]] = {}
    request = SearchRequest(source="sample")
    ensure = docs_module._ensure_worktree

    async def call() -> BaseException | None:
        with request_limits(_short_load()):
            result = await asyncio.gather(ensure(request, handlers, loads), return_exceptions=True)
        return result[0]

    async def scenario() -> list[BaseException | None]:
        first = await call()
        second = await call()
        release.set()
        await asyncio.gather(*loads.values(), return_exceptions=True)
        store.has_worktree = _answer(True)
        third = await call()
        return [first, second, third]

    # 実行
    results = asyncio.run(scenario())
    # 検証
    assert isinstance(results[0], WorktreeLoadingError)
    assert isinstance(results[1], WorktreeLoadingError)
    assert "timeouts.source_load_sec" in str(results[0])
    assert results[2] is None
    assert store.calls == [target]
    assert store.limits == [None]


def test_ensure_worktree_when_write(
    tmp_path: Path,
    make_mcp_handlers: Callable[..., Handlers],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """書き込みでも初めての読み込みを上限まで待つ（異常系）。"""
    # 準備
    target = _worktree_target(tmp_path, make_served_source, make_target)
    monkeypatch.setattr(docs_module, "resolve_write_target", _returning(target), raising=False)
    release = threading.Event()
    store = _fake_store(loaded=False, release=release)
    handlers = make_mcp_handlers(store=store)
    loads: dict[Path, asyncio.Future[object]] = {}
    request = WriteRequest(operations=[])
    ensure = docs_module._ensure_worktree

    async def scenario() -> BaseException | None:
        result = await asyncio.gather(ensure(request, handlers, loads), return_exceptions=True)
        release.set()
        await asyncio.gather(*loads.values(), return_exceptions=True)
        return result[0]

    # 実行
    with request_limits(_short_load()):
        result = asyncio.run(scenario())
    # 検証
    assert isinstance(result, WorktreeLoadingError)
    assert store.calls == [target]


def test_ensure_worktree_when_reload_slow(
    tmp_path: Path,
    make_mcp_handlers: Callable[..., Handlers],
    make_served_source: Callable[..., ServedSource],
    make_target: Callable[..., Target],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ワークツリーの設定の再読み込みも待ちの上限の内で待つ（異常系）。"""
    # 準備
    target = _worktree_target(tmp_path, make_served_source, make_target)
    release = threading.Event()
    reloads: list[object] = []

    def slow_reload(**kwargs: object) -> list[Target]:
        reloads.append(kwargs.get("reload_worktree", True))
        # 再読み込みつきの解決だけ、合図するまで終わらない
        if kwargs.get("reload_worktree", True):
            release.wait(timeout=10)
        return [target]

    monkeypatch.setattr(docs_module, "resolve_read_targets", slow_reload, raising=False)
    store = _fake_store(loaded=False)
    handlers = make_mcp_handlers(store=store)
    loads: dict[Path, asyncio.Future[object]] = {}
    ensure = docs_module._ensure_worktree

    async def scenario() -> tuple[BaseException | None, float]:
        started = time.monotonic()
        result = await asyncio.gather(
            ensure(SearchRequest(source="sample"), handlers, loads), return_exceptions=True
        )
        elapsed = time.monotonic() - started
        release.set()
        await asyncio.gather(*loads.values(), return_exceptions=True)
        return result[0], elapsed

    # 実行
    with request_limits(_short_load()):
        result, elapsed = asyncio.run(scenario())
    # 検証
    assert isinstance(result, WorktreeLoadingError)
    assert elapsed < 3
    assert reloads == [False, True]


def test_ensure_worktree_when_unresolved(
    make_mcp_handlers: Callable[..., Handlers],
) -> None:
    """場所を解けない要求は待たずにサービスへ渡す（正常系）。"""
    # 準備
    store = _fake_store(loaded=False)
    handlers = make_mcp_handlers(store=store)
    # 実行
    asyncio.run(docs_module._ensure_worktree(SearchRequest(source="sample"), handlers, {}))
    # 検証
    assert store.calls == []


def test_build_docs_mcp_when_write_gate(
    make_mcp_handlers: Callable[..., Handlers], monkeypatch: pytest.MonkeyPatch
) -> None:
    """書き込みの関所を待つ間は実行スロットを持たない（正常系）。"""
    # 準備
    called: list[str] = []

    def fake_write_lock_keys(request: WriteRequest, **kwargs: object) -> WriteLockKeys:
        return WriteLockKeys(repo=None, source_id=request.cwd or "")

    def fake_write_docs(request: WriteRequest, **kwargs: object) -> WriteResult:
        called.append(request.cwd or "")
        return WriteResult(applied=False, results=[])

    monkeypatch.setattr(docs_tools_module, "write_lock_keys", fake_write_lock_keys)
    monkeypatch.setattr(docs_tools_module, "write_docs", fake_write_docs)
    gates = WriteGates()
    mcp = build_docs_mcp(make_mcp_handlers(write_gates=gates))

    def arguments(cwd: str) -> YamlObject:
        return {"cwd": cwd, "operations": [{"op": "create", "kind": "x", "data": {}}]}

    async def scenario() -> tuple[list[str], list[str]]:
        held = WriteLockKeys(repo=None, source_id="sample")
        async with gates.hold(
            held,
            Deadline(
                limit_sec=30, key="timeouts.docs_mcp_write_deadline_sec", started=time.monotonic()
            ),
        ):
            waiting = [
                asyncio.create_task(mcp.call_tool("write_docs", arguments("sample")))
                for _ in range(DOCS_WORKERS + 1)
            ]
            await asyncio.wait_for(mcp.call_tool("write_docs", arguments("sample2")), timeout=10)
            before_release = list(called)
        await asyncio.gather(*waiting)
        return before_release, list(called)

    # 実行
    before_release, after_release = asyncio.run(scenario())
    # 検証
    assert before_release == ["sample2"]
    assert after_release.count("sample") == DOCS_WORKERS + 1
