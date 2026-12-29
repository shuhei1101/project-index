# テスト実行方法の `run_runner` が、`gh run watch` の途中停止後も実行の終了まで待機を再開してから結果を取得する

## 概要

テストをランナーで実行するエージェントが、`gh run watch` の途中停止に影響されず、実行の結論に一致する終了コードとログを取得できるようにする。

## 背景

[Issue #434](https://github.com/shuhei1101/project-index/issues/434) の不具合。
`gh run watch` は GitHub API の一時的なエラーで、実行の終了前に停止することがある。
`run_runner` は終了を確認せずにログを取得し、workflow が正常でも終了コード 1 で終わる。

関連する Issue:

| Issue | 関係 |
| --- | --- |
| [knowledge#758](https://github.com/shuhei1101/knowledge/issues/758)（[PR #760](https://github.com/shuhei1101/knowledge/pull/760)） | テスト実行方法のスキーマの記載例と記載ルールに、同じ修正を入れた（完了） |
| [#129](https://github.com/shuhei1101/project-index/issues/129)（[PR #139](https://github.com/shuhei1101/project-index/pull/139)） | 起動直後の実行を参照できるまでの待機を追加した（完了） |
| [#185](https://github.com/shuhei1101/project-index/issues/185)（[PR #186](https://github.com/shuhei1101/project-index/pull/186)） | 同じファイルの `run_all`・`run_one` を変更する（停止中） |

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理と変更箇所の由来 |
| [索引のサーバー](./索引のサーバー.mark.md) | `run_runner` の変更の計画書 |
