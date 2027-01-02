# YAML の load・dump は引数の型が Unknown になるため、使用する分だけ型を宣言する
from collections.abc import Callable
from pathlib import Path
from typing import IO

from ruamel.yaml.comments import Anchor
from ruamel.yaml.constructor import RoundTripConstructor
from ruamel.yaml.nodes import Node

class Representer:
    def add_representer[T](
        self, data_type: type[T], representer: Callable[[Representer, T], object]
    ) -> None: ...
    def represent_scalar(
        self, tag: str, value: str, style: str | None = None, anchor: Anchor | None = None
    ) -> object: ...

class Resolver:
    def resolve(self, kind: type[Node], value: str, implicit: tuple[bool, bool]) -> object: ...

class YAML:
    width: int | None
    preserve_quotes: bool | None
    default_flow_style: bool | None
    allow_unicode: bool
    Constructor: type[RoundTripConstructor]
    def __init__(self, *, typ: str | list[str] | None = None, pure: bool = False) -> None: ...
    @property
    def representer(self) -> Representer: ...
    @property
    def resolver(self) -> Resolver: ...
    def indent(
        self, mapping: int | None = None, sequence: int | None = None, offset: int | None = None
    ) -> None: ...
    def load(self, stream: Path | str | IO[str]) -> object: ...
    def compose(self, stream: Path | str | IO[str]) -> Node | None: ...
    def dump(self, data: object, stream: Path | IO[str]) -> None: ...
