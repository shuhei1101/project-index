"""端末が参照するルール索引で、project-index にも変更後の文書が案内されるかを確認する。"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

from _common import (  # noqa: E402  `__pycache__` を作らない設定の後に import する
    BRANCH,
    INDEX_NAME,
    KNOWLEDGE,
    StepError,
    failed_cases,
    report,
    run_git,
    run_git_network,
)


def main() -> int:
    """照合の結果と、origin の develop との一致を出力し、終了コードを返却する。"""
    try:
        text = (KNOWLEDGE / INDEX_NAME).read_text(encoding="utf-8")
        failures, count = failed_cases(text, switched_index=True)
        if failures:
            raise StepError(step="案内される文書", reason="\n".join(failures))
        print(f"案内される文書: ok（{count} 件の操作）")
        ref = "refs/reflection/rule-index-project-index-check"
        run_git_network("origin の索引", "fetch", "origin", f"+refs/heads/{BRANCH}:{ref}")
        if run_git("origin の索引", "show", f"{ref}:{INDEX_NAME}") != text:
            raise StepError(step="origin の索引", reason=f"端末の {INDEX_NAME} と一致しない")
        print("origin の索引: ok")
    except StepError as error:
        return report(error)
    return 0


if __name__ == "__main__":
    sys.exit(main())
