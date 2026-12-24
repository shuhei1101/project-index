# SQLite の json の列の構造を設定に宣言し、列の中のキーを検索の条件・並べ替え・集計・返却する項目に指定できるようにする

## 概要

エージェントが、SQLite の JSON の列の中にあるキーで、文書の絞り込み・数値の比較・並べ替え・集計・項目の指定をできるようにする。

## 背景

[Issue #450](https://github.com/shuhei1101/project-index/issues/450) の要望。
AI Monitor のフィードバックの記録は、発生の集計を JSON のオブジェクトの列 `occurrences`、対応案を JSON の配列の列 `responses` に持つ。
`type: json` の列は中の構造を宣言できず、`occurrences.count` などの指定が「知らない項目です」と拒否される。

関連する Issue と PR:

| Issue / PR | 関係 |
| --- | --- |
| [ai-monitor#4180](https://github.com/shuhei1101/ai-monitor/pull/4180) | 依頼元の作業 PR。この対応が入った後に、配信の設定へ構造を記載してマージする |
| [#255](https://github.com/shuhei1101/project-index/issues/255)（[PR #262](https://github.com/shuhei1101/project-index/pull/262)） | SQLite の表の行の配信と `columns[]` を追加した（完了） |
| [#448](https://github.com/shuhei1101/project-index/issues/448)（[PR #449](https://github.com/shuhei1101/project-index/pull/449)） | SQLite の行の文書を再利用する変更（完了）。行の定義が変わると、全ての行を読み直す |

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理と変更箇所の由来 |
| [索引のサーバー](./索引のサーバー.mark.md) | 構造の宣言と、検索・`describe`・設定の検査への反映の計画書 |
