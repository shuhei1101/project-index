"""YAML の読み込みと往復編集の読み書き。"""

import contextlib
import importlib
import re
from dataclasses import dataclass
from io import StringIO
from typing import TYPE_CHECKING

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap
from ruamel.yaml.error import MarkedYAMLError, YAMLError
from ruamel.yaml.nodes import CollectionNode, MappingNode, Node, ScalarNode, SequenceNode

if TYPE_CHECKING:
    from ruamel.yaml.main import Representer

# 項目のパス（マッピングはキーの値、配列は添字）
type ItemPath = tuple[str | int, ...]

YAML_WIDTH = 4096
YAML_INDENT = {"mapping": 2, "sequence": 4, "offset": 2}

# 値を持たないキーの行（`{キー}:` で終わる行。配列の要素の中のキーは `- ` の後ろの列）
_VALUELESS_KEY = re.compile(r"^(?P<indent> *)(?P<dash>(?:- )*)[^\s#-][^#]*?:\s*$")
# 配列の要素の行
_SEQUENCE_ITEM = re.compile(r"^(?P<indent> *)- ")


class YamlLoadError(ValueError):
    """YAML として読めないことを、ファイル・行・列・理由で表す。"""

    def __init__(
        self,
        reason: str,
        *,
        file: str | None = None,
        line: int | None = None,
        column: int | None = None,
    ) -> None:
        super().__init__(reason)
        self.file = file
        self.line = line
        self.column = column
        self.reason = reason

    def __str__(self) -> str:
        place = ":".join(str(part) for part in (self.file, self.line, self.column) if part)
        return f"{place}: {self.reason}" if place else self.reason


@dataclass(frozen=True)
class FlowEntryWithoutValue:
    """フロー形式のマッピングの中で、値の指示子 `:` を持たないエントリ 1 つ。"""

    # 最上位からそのエントリのキーまでのパス
    path: ItemPath
    # キーが始まる 1 始まりの行・列
    line: int
    column: int


def _error_from(error: Exception, file: str | None, text: str) -> YamlLoadError:
    """ruamel.yaml の誤りを、1 始まりの行と列を持つ `YamlLoadError` にする。"""
    mark = getattr(error, "problem_mark", None)
    # 誤りの 1 行目だけを理由にする
    reason = (getattr(error, "problem", None) or str(error)).strip().splitlines()[0]
    context = getattr(error, "context", None)
    if context:
        reason = f"{context}: {reason}"
    if mark is None:
        return YamlLoadError(reason, file=file)
    # ストリームの終わりで見つけた誤りは、最後の行に収める
    line = min(mark.line + 1, max(len(text.splitlines()), 1))
    return YamlLoadError(reason, file=file, line=line, column=mark.column + 1)


def load_yaml(text: str, *, file: str | None = None) -> object:
    """YAML の文字列を素の値で読む（C の解析で読み、読めなければ Python 実装で読み直す）。"""
    with contextlib.suppress(YAMLError):
        return YAML(typ="safe", pure=False).load(text)
    yaml = YAML(typ="safe", pure=True)
    try:
        return yaml.load(text)
    except MarkedYAMLError as error:
        raise _error_from(error, file, text) from error


def c_loader_available() -> bool:
    """ruamel.yaml.clib の C の解析を使用できるかを返す。"""
    try:
        cyaml = importlib.import_module("ruamel.yaml.cyaml")
    except ImportError:
        return False
    # ruamel.yaml.clib が無いと、`pure=False` でも Python 実装の Parser のまま
    parser: object = getattr(YAML(typ="safe", pure=False), "Parser", None)
    return parser is getattr(cyaml, "CParser", object())


def load_roundtrip(text: str, *, file: str | None = None) -> CommentedMap:
    """コメントと順序を保つ往復編集の形で YAML を読む。"""
    yaml = YAML(typ="rt", pure=True)
    # 引用符つきの文字列を、引用符の種類を持つ文字列で読む（書き出しで同じ引用符になる）
    yaml.preserve_quotes = True
    try:
        value = yaml.load(text)
    except MarkedYAMLError as error:
        raise _error_from(error, file, text) from error
    if value is None:
        return CommentedMap()
    if not isinstance(value, CommentedMap):
        msg = "最上位が辞書ではありません"
        raise YamlLoadError(msg, file=file)
    return value


def dump_roundtrip(doc: CommentedMap, *, original: str | None = None) -> str:
    """往復編集の値を、コメント・順序・字下げを保って文字列にする。"""
    yaml = YAML(typ="rt", pure=True)
    yaml.width = YAML_WIDTH
    # 元の文字列があれば配列の字下げを合わせ、無ければ既定の字下げで書き出す
    indent = YAML_INDENT if original is None else _indent_of(original)
    yaml.indent(**indent)
    yaml.preserve_quotes = True
    yaml.representer.add_representer(str, _represent_str)
    stream = StringIO()
    yaml.dump(doc, stream)
    dumped = stream.getvalue()
    # 元の文字列があれば、値の変わらないフロー形式のコレクションを元の書き方に戻す
    return dumped if original is None else _restore_flow_text(dumped, original)


def reads_as_string(text: str) -> bool:
    """引用符なしの文字列が、YAML 1.2 と 1.1 のどちらの読み込みでも文字列になるかを返す。"""
    raise NotImplementedError


def keep_quote_style(original: str, value: str) -> str:
    """書き換えた値を、元の値が引用符つきなら同じ引用符の種類の文字列にして返す。"""
    raise NotImplementedError


def flow_entries_without_value(
    text: str, *, file: str | None = None
) -> list[FlowEntryWithoutValue]:
    """フロー形式のマッピングの中の、値の指示子 `:` を持たないエントリを集める。"""
    root = _compose(text, file=file)
    entries: list[FlowEntryWithoutValue] = []
    if root is not None:
        _collect_entries_without_value(root, (), text, entries)
    return entries


@dataclass(frozen=True)
class _YamlNode:
    """`compose` したノードのうち、パスと文字列の範囲をたどるのに使う値だけを持つ。"""

    # マッピングなら真
    mapping: bool
    # フロー形式（`{}`・`[]`）のコレクションなら真
    flow: bool
    # 文字列の範囲（`start_mark.index`〜`end_mark.index`）と、始まりの 0 始まりの行・列
    start: int
    end: int
    line: int
    column: int
    # スカラーの値。コレクションは `None`
    scalar: str | None
    # マッピングのキーと値の組・配列の要素
    pairs: tuple[tuple[_YamlNode, _YamlNode], ...]
    items: tuple[_YamlNode, ...]


def _compose(text: str, *, file: str | None) -> _YamlNode | None:
    """往復編集の YAML でノードにする（空の文字列は `None`）。"""
    # ruamel.yaml の `compose` とノードは型を持たないため、ここで型を持つ値に移す
    yaml = YAML(typ="rt", pure=True)
    try:
        raw = yaml.compose(text)
    except MarkedYAMLError as error:
        raise _error_from(error, file, text) from error
    return None if raw is None else _to_node(raw)


def _to_node(source: Node) -> _YamlNode:
    """ruamel.yaml のノードを `_YamlNode` にする。"""
    pairs: tuple[tuple[_YamlNode, _YamlNode], ...] = ()
    items: tuple[_YamlNode, ...] = ()
    # マッピング: キーと値の組 / 配列: 要素 / スカラー: 値だけ
    if isinstance(source, MappingNode):
        pairs = tuple((_to_node(key), _to_node(value)) for key, value in source.value)
    elif isinstance(source, SequenceNode):
        items = tuple(_to_node(item) for item in source.value)
    return _YamlNode(
        mapping=isinstance(source, MappingNode),
        flow=isinstance(source, CollectionNode) and bool(source.flow_style),
        start=source.start_mark.index,
        end=source.end_mark.index,
        line=source.start_mark.line,
        column=source.start_mark.column,
        scalar=str(source.value) if isinstance(source, ScalarNode) else None,
        pairs=pairs,
        items=items,
    )


def _children(node: _YamlNode, path: ItemPath) -> list[tuple[ItemPath, _YamlNode]]:
    """マッピング・配列の子のノードを、項目のパスと並べて返す（スカラーでないキーの配下は除く）。"""
    if node.mapping:
        return [((*path, key.scalar), value) for key, value in node.pairs if key.scalar is not None]
    return [((*path, index), item) for index, item in enumerate(node.items)]


def _collect_entries_without_value(
    node: _YamlNode, path: ItemPath, text: str, entries: list[FlowEntryWithoutValue]
) -> None:
    """ノードの配下から、値の指示子を持たないフロー形式のマッピングのエントリを集める。"""
    # フロー形式のマッピング: エントリごとに値の指示子の有無を確認する
    if node.mapping and node.flow:
        for key, value in node.pairs:
            if key.scalar is not None and _lacks_value_indicator(key, value, text):
                entries.append(
                    FlowEntryWithoutValue(
                        path=(*path, key.scalar), line=key.line + 1, column=key.column + 1
                    )
                )
    for child_path, child in _children(node, path):
        _collect_entries_without_value(child, child_path, text, entries)


def _lacks_value_indicator(key: _YamlNode, value: _YamlNode, text: str) -> bool:
    """値が空のスカラーで、キーの後ろの最初の空白でない文字が `:` でないかを返す。"""
    empty = value.scalar == "" and value.start == value.end
    return empty and text[key.end :].lstrip(" \t\r\n")[:1] != ":"


def _flow_ranges(node: _YamlNode, path: ItemPath) -> dict[ItemPath, tuple[int, int]]:
    """ほかのフロー形式の中にないフロー形式のコレクションを、パス → 文字列の範囲で集める。"""
    # フロー形式のコレクション: 範囲を記録し、中はたどらない
    if node.flow:
        return {path: (node.start, node.end)}
    ranges: dict[ItemPath, tuple[int, int]] = {}
    for child_path, child in _children(node, path):
        ranges.update(_flow_ranges(child, child_path))
    return ranges


def _same_value(left: str, right: str) -> bool:
    """2 つの範囲の文字列を読んだ値が等しいかを返す（どちらかを読めなければ `False`）。"""
    try:
        return load_yaml(left) == load_yaml(right)
    except YamlLoadError:
        # 範囲の外のアンカーを指すエイリアスなど、範囲だけでは読めない: 書き出したまま残す
        return False


def _restore_flow_text(dumped: str, original: str) -> str:
    """書き出した文字列の、値の変わらないフロー形式のコレクションを元の文字列に戻す。"""
    original_root = _compose(original, file=None)
    dumped_root = _compose(dumped, file=None)
    if original_root is None or dumped_root is None:
        return dumped
    original_ranges = _flow_ranges(original_root, ())
    dumped_ranges = _flow_ranges(dumped_root, ())
    pieces: list[str] = []
    copied = 0
    # ほかの範囲に含まれない範囲だけのため、前から順につなぐ
    for path, (start, end) in sorted(dumped_ranges.items(), key=lambda item: item[1][0]):
        # エイリアスのパスは参照先と同じ範囲を持つ: 置き換えた範囲を重ねてつながない
        if path not in original_ranges or start < copied:
            continue
        source_start, source_end = original_ranges[path]
        source = original[source_start:source_end]
        current = dumped[start:end]
        # 同じ文字列: 置き換えても変わらないため、値を読まずに残す
        if source == current or not _same_value(source, current):
            continue
        pieces += [dumped[copied:start], source]
        copied = end
    return "".join([*pieces, dumped[copied:]])


def _indent_of(original: str) -> dict[str, int]:
    """元の文字列の最初の配列の `- ` の位置から、書き出しの字下げを決める。"""
    lines = original.splitlines()
    for index, line in enumerate(lines):
        key = _VALUELESS_KEY.match(line)
        if key is None:
            continue
        key_column = len(key.group("indent")) + len(key.group("dash"))
        following = next(
            (
                rest
                for rest in lines[index + 1 :]
                if rest.strip() and not rest.lstrip().startswith("#")
            ),
            None,
        )
        # 値を持たないキーの後ろに行が無ければ、配列は見つからない
        if following is None:
            break
        item = _SEQUENCE_ITEM.match(following)
        # 次の行が `- ` で始まらない（入れ子の辞書）か、キーより左にあるときは次のキーを確認する
        if item is None or len(item.group("indent")) < key_column:
            continue
        # 次の行が `- ` で始まる: その列とキーの列の差を配列の字下げにする
        offset = len(item.group("indent")) - key_column
        return {"mapping": YAML_INDENT["mapping"], "sequence": offset + 2, "offset": offset}
    # 配列が見つからないときは既定の字下げ
    return YAML_INDENT


def _represent_str(representer: Representer, data: str) -> object:
    """改行を含む引用符なしの文字列をブロックのリテラル（`|-`）で書く。"""
    if "\n" in data:
        return representer.represent_scalar("tag:yaml.org,2002:str", data, style="|")
    return representer.represent_scalar("tag:yaml.org,2002:str", data)
