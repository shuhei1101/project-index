# records を持つ行の write_docs の create で、要素を追加する管理用の YAML を new_path で選べるようにする

## 概要

エージェントが `records` を持つ行の `write_docs` の `create` に `new_path` を指定して、要素を追加する管理用の YAML を行の `paths` に該当するファイルから選べるようにする。

## 背景

[Issue #320](https://github.com/shuhei1101/project-index/issues/320) の要望。
AI Monitor のレビュー観点（種類 `review_aspect`）は、`paths: ["docs/checksheet/review-aspects-common.yaml", "docs/checksheet/review-aspects-*.yaml"]`・`records: aspects` の行で、成果物の種類ごとに 1 ファイルへ観点を分けて持つ。
今の `create` は、`records` を持つ行では要素を追加するファイルを行の `paths` の先頭に決め、`new_path` を引数の誤りにする（[src/project_index/features/write/placement.py](https://github.com/shuhei1101/project-index/blob/1b24a65b/src/project_index/features/write/placement.py) の `requested_document_path`）。
そのため、どの成果物の種類の観点も `review-aspects-common.yaml` へ追加され、要件・インターフェース定義などのファイルへは追加できない。
[shuhei1101/ai-monitor#3943](https://github.com/shuhei1101/ai-monitor/pull/3943) で作る、レビュー観点を直コミットで追加するスキルがこの指定を使用する。

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書 |
