import importlib
import random
from datetime import date
from typing import TYPE_CHECKING

import pytest
from ruamel.yaml.comments import CommentedMap

from project_index.shared import yaml_plain as yaml_plain_module
from project_index.shared.yaml_io import dump_roundtrip
from project_index.shared.yaml_plain import dump_plain

if TYPE_CHECKING:
    from project_index.shared.json_types import YamlObject, YamlValue

# ランダムな文字列を作る断片。YAML の指示子・引用符・空白・制御文字・全角文字・型を持つ単語を含める
_FRAGMENTS = [
    *["a", "b", "あ", "漢", "\u3000", "😀", "1", "0", ".", "-", "~", "=", "<<", "e"],
    *[":", "#", ",", "[", "]", "{", "}", "&", "*", "!", "|", ">", "%", "@", "`", "?"],
    *["'", '"', "\\", " ", " ", "\n", "\n", "\t", "\r", "\x07", "\x85", "\u2028", "\ufeff", "\xa0"],
    *["true", "null", "2026-12-24", "1e3", "0x1f", "---", "...", "7:02", "on", "y"],
]
_KEYS = ["k", "x1", "名前", "true", "12", "a b", "", "on", "7:02"]
_SCALARS: list[YamlValue] = [None, True, False, 0, -5, 10**20, 1.0, -0.5, 1e20, 1e-7, 3.14]


def _random_text(rng: random.Random) -> str:
    """断片をつないだ文字列を作る。"""
    return "".join(rng.choices(_FRAGMENTS, k=rng.randint(0, 6)))


def _random_value(rng: random.Random, depth: int = 0) -> YamlValue:
    """文字列・ほかのスカラー・配列・辞書のどれかを作る（入れ子は 3 段まで）。"""
    kind = "text" if depth > 2 else rng.choices(["text", "scalar", "list", "dict"], [6, 1, 2, 2])[0]
    if kind == "text":
        return _random_text(rng)
    if kind == "scalar":
        return rng.choice(_SCALARS)
    if kind == "list":
        return [_random_value(rng, depth + 1) for _ in range(rng.randint(0, 3))]
    return {rng.choice(_KEYS): _random_value(rng, depth + 1) for _ in range(rng.randint(0, 3))}


@pytest.fixture
def roundtrip_calls(monkeypatch: pytest.MonkeyPatch) -> list[CommentedMap]:
    """往復編集の書き出しの呼び出しを記録し、本物を呼ぶ。"""
    calls: list[CommentedMap] = []

    def recording(doc: CommentedMap) -> str:
        calls.append(doc)
        return dump_roundtrip(doc)

    monkeypatch.setattr(yaml_plain_module, "dump_roundtrip", recording)
    return calls


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param("x", "a: x\n", id="plain"),
        pytest.param("", "a: ''\n", id="empty_text"),
        pytest.param("1", "a: '1'\n", id="number_text"),
        pytest.param("true", "a: 'true'\n", id="boolean_text"),
        pytest.param("2026-12-24", "a: '2026-12-24'\n", id="date_text"),
        pytest.param("7:02", "a: '7:02'\n", id="sexagesimal_text"),
        pytest.param("on", "a: 'on'\n", id="yaml11_boolean_text"),
        pytest.param("99:99", "a: 99:99\n", id="colon_text"),
        pytest.param("a: b", "a: 'a: b'\n", id="single_quoted"),
        pytest.param("it's: b", 'a: "it\'s: b"\n', id="double_quoted"),
        pytest.param("x\ny", "a: |-\n  x\n  y\n", id="literal_strip"),
        pytest.param("x\ny\n", "a: |\n  x\n  y\n", id="literal_clip"),
        pytest.param(None, "a:\n", id="none"),
        pytest.param(True, "a: true\n", id="boolean"),
        pytest.param(1, "a: 1\n", id="integer"),
        pytest.param(1.0, "a: 1.0\n", id="float"),
        pytest.param([], "a: []\n", id="empty_list"),
        pytest.param({}, "a: {}\n", id="empty_dict"),
        pytest.param(
            ["x", {"k": 1, "l": ["y"]}],
            "a:\n  - x\n  - k: 1\n    l:\n      - y\n",
            id="nested",
        ),
    ],
)
def test_dump_plain(value: YamlValue, expected: str, roundtrip_calls: list[CommentedMap]) -> None:
    """値の種類ごとの書式で書き出す（正常系）。"""
    # 準備
    data: YamlObject = {"a": value}
    # 実行
    result = dump_plain(data)
    # 検証
    assert result == expected
    assert roundtrip_calls == []


_SHARED: list[YamlValue] = ["x"]


@pytest.mark.parametrize(
    "data",
    [
        pytest.param({"a": date(2026, 12, 24)}, id="date"),
        pytest.param({"a": 1e20}, id="exponent_float"),
        pytest.param({"a": float("inf")}, id="infinity"),
        pytest.param({"a": "x\ty"}, id="tab"),
        pytest.param({"a": "x\u2028y"}, id="line_separator"),
        pytest.param({"a": " x\ny"}, id="leading_space_lines"),
        pytest.param({"a": "x\n\n"}, id="trailing_newlines"),
        pytest.param({"a": "word " * 1000 + "end"}, id="folded_line"),
        pytest.param({"1": "x"}, id="quoted_key"),
        pytest.param({"on": "x"}, id="yaml11_quoted_key"),
        pytest.param({"k" * 123: "x"}, id="long_key"),
        pytest.param({"a": [None]}, id="none_in_list"),
        pytest.param({"a": [["x"]]}, id="list_in_list"),
        pytest.param({"a": _SHARED, "b": _SHARED}, id="shared_list"),
        pytest.param({}, id="empty"),
    ],
)
def test_dump_plain_when_unsupported(data: YamlObject, roundtrip_calls: list[CommentedMap]) -> None:
    """書式を確定できない値は、往復編集の書き出しに任せる（正常系）。"""
    # 準備
    expected = dump_roundtrip(CommentedMap(data))
    # 実行
    result = dump_plain(data)
    # 検証
    assert result == expected
    assert len(roundtrip_calls) == 1


@pytest.mark.parametrize(
    ("data", "calls"),
    [
        pytest.param({"k" * 122: 1}, 0, id="top_122"),
        pytest.param({"k" * 123: 1}, 1, id="top_123"),
        pytest.param({"a": [{"あ" * 122: 1}]}, 0, id="nested_122"),
        pytest.param({"a": [{"あ" * 123: 1}]}, 1, id="nested_123"),
    ],
)
def test_dump_plain_when_long_key(
    data: YamlObject, calls: int, roundtrip_calls: list[CommentedMap]
) -> None:
    """1 行で書き出せる長さのキーのみを自分で書き出す（正常系）。"""
    # 準備
    expected = dump_roundtrip(CommentedMap(data))
    # 実行
    result = dump_plain(data)
    # 検証
    assert result == expected
    assert len(roundtrip_calls) == calls


def test_dump_plain_when_rules_loaded(monkeypatch: pytest.MonkeyPatch) -> None:
    """型の判定の規則を、モジュールの読み込み時に揃える（正常系）。"""
    # 準備
    importlib.reload(yaml_plain_module)

    def fail(*_args: object) -> None:
        message = "規則を追加しました"
        raise AssertionError(message)

    monkeypatch.setattr(
        "ruamel.yaml.resolver.VersionedResolver.add_version_implicit_resolver", fail
    )
    # 実行
    result = yaml_plain_module.dump_plain({"a": "1"})
    # 検証
    assert result == "a: '1'\n"


def test_dump_plain_when_random_values() -> None:
    """どの値でも、往復編集の書き出しと同じ文字列にする（正常系）。"""
    # 準備
    rng = random.Random(449)  # noqa: S311
    values: list[YamlObject] = [
        {"id": _random_text(rng), "v": _random_value(rng)} for _ in range(2000)
    ]
    expected = [dump_roundtrip(CommentedMap(value)) for value in values]
    # 実行
    results = [dump_plain(value) for value in values]
    # 検証
    assert results == expected
