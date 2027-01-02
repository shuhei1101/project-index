# ruamel.yaml のノードは型を持たないため、使用する分だけ型を宣言する
class _Mark:
    index: int
    line: int
    column: int

class Node:
    tag: object
    start_mark: _Mark
    end_mark: _Mark

class ScalarNode(Node):
    value: str
    style: str | None

class CollectionNode(Node):
    flow_style: bool | None

class SequenceNode(CollectionNode):
    value: list[Node]

class MappingNode(CollectionNode):
    value: list[tuple[Node, Node]]
