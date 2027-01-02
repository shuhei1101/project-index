# ruamel.yaml のConstructorは引数か戻り値の型が Unknown になるため、使用する分だけ型を宣言する
from ruamel.yaml.nodes import ScalarNode

class RoundTripConstructor:
    def construct_scalar(self, node: ScalarNode) -> object: ...
