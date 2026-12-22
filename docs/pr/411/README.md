# ID のキーを持たない records の種類への要素の追加・update による mdmark の CLI の入れ直し・開発ドキュメントのタブの構成を修正する

## 概要

エージェントと画面が、ID のキーを持たない要素の種類（ルール索引のエントリなど）に `write_docs` と書き込みの API で要素を追加できるようにする。
管理の MCP の `update` による mdmark の CLI の入れ直しを成功させ、開発ドキュメントのタブを規約の構成に合わせる。

## 背景

[Issue #409](https://github.com/shuhei1101/project-index/issues/409) の要望。次の 3 件をまとめて対応する。

| Issue | 現状 |
| --- | --- |
| [#402](https://github.com/shuhei1101/project-index/issues/402) | 操作の `id` を省くと `ids.format` が無い違反、指定すると要素のスキーマの違反になり、`create` のどの呼び方でも要素を追加できない |
| [#404](https://github.com/shuhei1101/project-index/issues/404) | `npm install -g github:shuhei1101/mdmark#develop` が終了コード 254・`spawn sh ENOENT` で失敗する。[PR #400](https://github.com/shuhei1101/project-index/pull/400) の反映作業で発生した |
| [#403](https://github.com/shuhei1101/project-index/issues/403) | タブが 6 つあり、「コード」「用語集」が規約『開発ドキュメントのナビゲーション』の構成に無い |

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理と変更箇所の由来 |
| [索引のサーバー](./索引のサーバー.mark.md) | 書き込み・更新・配信の設定の計画書 |
| [プラグイン](./プラグイン.mark.md) | スキル global-setup の計画書 |
