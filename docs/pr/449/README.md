# SQLite の表の再読み込みで、値が変わっていない行の文書を再利用し、文書の作成時間を短縮する

## 概要

エージェントが、SQLite のファイルへの書き込みの直後と、サーバーの再起動の直後も、待たされずに文書を検索できるようにする。

## 背景

[Issue #448](https://github.com/shuhei1101/project-index/issues/448) の不具合。
SQLite のファイルが変わるたびに、値が変わっていない行も含めて全ての文書を作り直し、1,981 件の表で約 3.5 秒かかる。
`kind` で絞らない検索は配信元の全ての種類を読み込むため、設計書や規約の検索も同じ時間だけ遅くなる。
時間の約 95% は、文書の本文の YAML を作成する処理が占める。

関連する Issue と PR:

| Issue / PR | 関係 |
| --- | --- |
| [ai-monitor#4180](https://github.com/shuhei1101/ai-monitor/pull/4180) | フィードバックの記録を配信する起点の作業 PR。この修正が develop に入った後にマージする |
| [#255](https://github.com/shuhei1101/project-index/issues/255)（[PR #262](https://github.com/shuhei1101/project-index/pull/262)） | SQLite の表の行の配信を追加した（完了） |
| [#399](https://github.com/shuhei1101/project-index/issues/399)（[PR #405](https://github.com/shuhei1101/project-index/pull/405)） | キャッシュの台帳と上限を追加した（完了）。再利用する文書も台帳の合計と一致させる |

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理と変更箇所の由来 |
| [索引のサーバー](./索引のサーバー.mark.md) | 行の文書の再利用と、本文の作成の短縮の計画書 |
