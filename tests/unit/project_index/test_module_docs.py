from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from ruamel.yaml import YAML

from project_index.shared.narrowing import is_dict, is_list
from tests.conftest import dig

REPO_ROOT = Path(__file__).parents[3]
DOCS_DIR = REPO_ROOT / "docs" / "module"
SRC_DIR = REPO_ROOT / "src"
# `container` がこの名前で始まる要素だけを `src/` のファイルと照らす
PACKAGE = "project_index/"
TYPE_KEYS = ("data_models", "classes", "enums", "function_types")
# 引数の照合から除く、束縛される最初の引数
BOUND_ARGS = ("self", "cls")
PROPERTY_DECORATORS = ("property", "cached_property")
# 分類を表すタグの頭と、分類のグループを並べる `nav` のグループの名前
SCOPE_PREFIX = "scope:"
MODULE_GROUP = "モジュール構成"
QUALIFIED = re.compile(r"\b(?:[A-Za-z_]\w*\.)+([A-Za-z_]\w*)")


@dataclass
class Signature:
    """関数・メソッドの引数の名前と注釈の文字列。"""

    args: dict[str, str | None] = field(default_factory=dict[str, str | None])


@dataclass
class SourceType:
    """実装の型のメソッドと基底の名前。"""

    methods: dict[str, Signature] = field(default_factory=dict[str, Signature])
    # `@property` で定義したもの（設計書の `methods` に無くてよい）
    properties: set[str] = field(default_factory=set[str])
    bases: list[str] = field(default_factory=list[str])


@dataclass
class SourceModule:
    """実装の 1 ファイルの最上位の定義。"""

    functions: dict[str, Signature] = field(default_factory=dict[str, Signature])
    types: dict[str, SourceType] = field(default_factory=dict[str, SourceType])
    # 型エイリアスなど、代入で定義した名前
    names: set[str] = field(default_factory=set[str])


@dataclass
class DocModule:
    """設計書の 1 つの `container` の要素。"""

    functions: dict[str, dict[str, str | None]] = field(
        default_factory=dict[str, dict[str, str | None]]
    )
    types: dict[str, dict[str, dict[str, str | None]] | None] = field(
        default_factory=dict[str, dict[str, dict[str, str | None]] | None]
    )
    descriptions: list[str] = field(default_factory=list[str])


def _normalize(annotation: str | None) -> str | None:
    """注釈の引用符・空白・修飾名の差を除く。"""
    if annotation is None:
        return None
    text = annotation.replace('"', "").replace("'", "")
    text = QUALIFIED.sub(r"\1", text)
    return re.sub(r"\s+", "", text)


def _signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> Signature:
    """関数の定義から引数の名前と注釈を取り出す。"""
    params = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
    params += [arg for arg in (node.args.vararg, node.args.kwarg) if arg is not None]
    return Signature(
        args={
            arg.arg: _normalize(ast.unparse(arg.annotation) if arg.annotation else None)
            for arg in params
            if arg.arg not in BOUND_ARGS
        }
    )


def _is_property(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """プロパティか。"""
    return any(
        ast.unparse(decorator).split(".")[-1] in PROPERTY_DECORATORS
        or ast.unparse(decorator).endswith((".setter", ".deleter"))
        for decorator in node.decorator_list
    )


def _source_module(path: Path) -> SourceModule:
    """実装のファイルを `ast` で解析し、最上位の公開の定義を集める。"""
    module = SourceModule()
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        # 最上位の関数
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            module.functions[node.name] = _signature(node)
        # 最上位の型と、その公開のメソッド
        elif isinstance(node, ast.ClassDef):
            module.types[node.name] = SourceType(
                methods={
                    item.name: _signature(item)
                    for item in node.body
                    if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef)
                },
                properties={
                    item.name
                    for item in node.body
                    if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef)
                    and _is_property(item)
                },
                bases=[ast.unparse(base).split(".")[-1] for base in node.bases],
            )
        # 代入・型エイリアスの名前
        elif isinstance(node, ast.Assign):
            module.names.update(t.id for t in node.targets if isinstance(t, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            module.names.add(node.target.id)
        elif isinstance(node, ast.TypeAlias):
            module.names.add(node.name.id)
    return module


def _items(value: object) -> list[dict[object, object]]:
    """設計書の配列の値から、辞書の要素だけを返却する（無ければ空）。"""
    return [item for item in value if is_dict(item)] if is_list(value) else []


def _doc_args(element: dict[object, object]) -> dict[str, str | None]:
    """設計書の関数・メソッドの `args` を名前と注釈の文字列にする。"""
    return {
        str(arg["name"]): _normalize(str(arg["type"]) if arg.get("type") else None)
        for arg in _items(element.get("args"))
    }


def _doc_modules(doc: object) -> dict[str, DocModule]:
    """設計書の要素を `container` ごとに集める。"""
    modules: dict[str, DocModule] = {}
    if not is_dict(doc):
        return modules
    for element in _items(doc.get("functions")):
        container = str(element["container"])
        modules.setdefault(container, DocModule()).functions[str(element["name"])] = _doc_args(
            element
        )
    for key in TYPE_KEYS:
        for element in _items(doc.get(key)):
            entry = modules.setdefault(str(element["container"]), DocModule())
            methods = element.get("methods")
            entry.types[str(element["name"])] = (
                None if methods is None else {str(m["name"]): _doc_args(m) for m in _items(methods)}
            )
            entry.descriptions.append(str(element.get("description") or ""))
    return modules


def _exception_documented(name: str, source: SourceModule, doc: DocModule) -> bool:
    """基底の例外の `description` に名前が記載された子クラスか。"""
    bases = source.types[name].bases
    return any(base in doc.types for base in bases) and any(
        f"`{name}`" in text for text in doc.descriptions
    )


def _signature_errors(where: str, doc_args: dict[str, str | None], src: Signature) -> list[str]:
    """引数の名前の集合と注釈の文字列のずれを返却する。"""
    if set(doc_args) != set(src.args):
        return [f"{where}: 引数の名前が違う（設計書 {sorted(doc_args)}・実装 {sorted(src.args)}）"]
    return [
        f"{where}({name}): 注釈が違う（設計書 {doc_args[name]}・実装 {src.args[name]}）"
        for name in doc_args
        if doc_args[name] != src.args[name]
    ]


def _type_errors(
    container: str, name: str, doc_methods: dict[str, dict[str, str | None]] | None, src: SourceType
) -> list[str]:
    """型のメソッドのずれを返却する。"""
    if doc_methods is None:
        return []
    errors = [
        f"{container}: {name}.{method} が設計書の methods に無い"
        for method in src.methods
        if not method.startswith("_") and method not in src.properties and method not in doc_methods
    ]
    for method, args in doc_methods.items():
        if method not in src.methods:
            errors.append(f"{container}: {name}.{method} が実装に無い")
            continue
        errors += _signature_errors(f"{container}: {name}.{method}", args, src.methods[method])
    return errors


def _module_errors(container: str, doc: DocModule) -> list[str]:
    """1 つの `container` の設計書と実装のずれを返却する。"""
    path = SRC_DIR / container
    if not path.exists():
        return [f"{container}: 実装のファイルが無い"]
    source = _source_module(path)
    defined = {*source.functions, *source.types, *source.names}
    errors = [
        f"{container}: {name} が実装に無い"
        for name in (*doc.functions, *doc.types)
        if name not in defined
    ]
    errors += [
        f"{container}: {name} が設計書に無い"
        for name in (*source.functions, *source.types)
        if not name.startswith("_")
        and name not in doc.functions
        and name not in doc.types
        and not (name in source.types and _exception_documented(name, source, doc))
    ]
    for name, args in doc.functions.items():
        if name in source.functions:
            errors += _signature_errors(f"{container}: {name}", args, source.functions[name])
    for name, methods in doc.types.items():
        if name in source.types:
            errors += _type_errors(container, name, methods, source.types[name])
    return errors


def _doc_errors(doc_path: Path) -> list[str]:
    """設計書 1 つの、`src/` のファイルを指す要素と実装のずれを返却する。"""
    doc = YAML(typ="safe").load(doc_path.read_text(encoding="utf-8"))
    return [
        error
        for container, entry in _doc_modules(doc).items()
        if container.startswith(PACKAGE)
        for error in _module_errors(container, entry)
    ]


def _doc_paths() -> list[Path]:
    """照合するモジュール構成の設計書。"""
    return sorted(DOCS_DIR.glob("*.py.yaml"))


@pytest.mark.parametrize("doc_path", _doc_paths(), ids=lambda path: path.name)
def test_module_docs(doc_path: Path) -> None:
    """設計書の要素と実装の定義が一致する（正常系）。"""
    # 実行
    errors = _doc_errors(doc_path)
    # 検証
    assert errors == []


def _nav_scopes(items: object) -> list[str]:
    """`nav` の項目を入れ子までたどり、`auto` の条件が指定する `scope:` のタグを集める。"""
    scopes: list[str] = []
    for item in _items(items):
        scopes += _nav_scopes(item.get("items"))
        auto = item.get("auto")
        condition = auto.get("filter") if is_dict(auto) else None
        if is_dict(condition) and is_list(values := condition.get("values")):
            scopes += [str(value) for value in values if str(value).startswith(SCOPE_PREFIX)]
    return scopes


def _module_groups(items: object) -> list[dict[object, object]]:
    """`nav` の項目を入れ子までたどり、「モジュール構成」のグループを集める。"""
    groups: list[dict[object, object]] = []
    for item in _items(items):
        if item.get("group") == MODULE_GROUP:
            groups.append(item)
        groups += _module_groups(item.get("items"))
    return groups


def _scope_errors(documents: dict[str, list[str]], groups: list[str]) -> list[str]:
    """設計書の `scope:` のタグの過不足と、`nav` のグループの条件との食い違いを返却する。"""
    errors = [
        f"{name}: scope のタグは 1 つのみにする（{scopes}）"
        for name, scopes in documents.items()
        if len(scopes) != 1
    ]
    errors += [
        f"{name}: {scope} の nav のグループが無い"
        for name, scopes in documents.items()
        for scope in scopes
        if scope not in groups
    ]
    used = {scope for scopes in documents.values() for scope in scopes}
    errors += [f"{scope} のタグを持つ設計書が無い" for scope in groups if scope not in used]
    return errors


def test_module_docs_when_scope() -> None:
    """設計書の分類のタグと、サイドバーのグループの条件が一致する（正常系）。"""
    # 準備
    yaml = YAML(typ="safe")
    nav = dig(yaml.load((REPO_ROOT / "project-index.yaml").read_text(encoding="utf-8")), "nav")
    groups = [
        scope
        for tab in _items(dig(nav, "tabs"))
        for group in _module_groups(tab.get("items"))
        for scope in _nav_scopes(group.get("items"))
    ]
    documents = {
        path.name: [
            str(tag["name"])
            for tag in _items(dig(yaml.load(path.read_text(encoding="utf-8")), "tags"))
            if str(tag["name"]).startswith(SCOPE_PREFIX)
        ]
        for path in sorted(DOCS_DIR.glob("MOD-*.yaml"))
    }
    # 実行
    errors = _scope_errors(documents, groups)
    # 検証
    assert groups != []
    assert errors == []


def test_scope_errors() -> None:
    """付け忘れ・2 つ以上のタグ・グループに無いタグ・設計書の無いグループを検出する（異常系）。"""
    # 準備
    documents = {
        "none.yaml": [],
        "two.yaml": ["scope:a", "scope:b"],
        "unknown.yaml": ["scope:x"],
        "ok.yaml": ["scope:a"],
    }
    # 実行
    errors = _scope_errors(documents, ["scope:a", "scope:b", "scope:c"])
    # 検証
    assert errors == [
        "none.yaml: scope のタグは 1 つのみにする（[]）",
        "two.yaml: scope のタグは 1 つのみにする（['scope:a', 'scope:b']）",
        "unknown.yaml: scope:x の nav のグループが無い",
        "scope:c のタグを持つ設計書が無い",
    ]
