# SQLite の行を持つ配信元で、文書の改名と、参照を除外する削除を実行可能にする

## 概要

エージェントが、SQLite の行を配信している配信元でも、文書の改名と、参照を除外する削除を実行できるようにする。

## 背景

[Issue #458](https://github.com/shuhei1101/project-index/issues/458) の不具合。
`write_docs` の `rename` と `delete_docs` の `on_referenced: unlink` が、SQLite の行の文書を参照元として書き換えようとし、DB ファイルを UTF-8 の文字列として読み込んで失敗する。
ai-monitor の配信元では、どの文書も改名できない。

関連する Issue と PR:

| Issue / PR | 関係 |
| --- | --- |
| [ai-monitor#4220](https://github.com/shuhei1101/ai-monitor/issues/4220)（[PR #4236](https://github.com/shuhei1101/ai-monitor/pull/4236)） | 依頼元。改名を `git mv` で代替している |
| [#255](https://github.com/shuhei1101/project-index/issues/255)（[PR #262](https://github.com/shuhei1101/project-index/pull/262)） | SQLite の表の行の配信を追加した（完了） |

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理と変更箇所の由来 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書 |
