# write_docs で触っていない項目のフロー形式の書き方を保ち、カンマで分かれたキーを検査で違反にする

## 概要

`write_docs` で `set` した後も、触っていない項目のフロー形式（`{}`・`[]`）の記載方法が元のまま残り、フロー形式の中で `,` によって値が `null` のキーに分かれた箇所を書き込みのときに違反として通知する。

## 背景

[Issue #306](https://github.com/shuhei1101/project-index/issues/306) の要望。
aituber の作業 PR [shuhei1101/aituber#344](https://github.com/shuhei1101/aituber/pull/344) で `tags` だけを `set` したとき、触っていない `description` のフロー形式の値が `2, 000 …: null` の表記に書き直され、`[{title: 導入}]` も `[title: 導入]` に変わった。
値は書き込む前から `,` で分かれて解釈されており（[task-reviewer の確認](https://github.com/shuhei1101/project-index/issues/306#issuecomment-7259764402)）、ユーザーは記載方法の維持と分かれたキーの検査の両方を選んだ（[回答](https://github.com/shuhei1101/project-index/issues/306#issuecomment-7259821457)）。
インターフェース定義 [文書の書き込み](https://github.com/shuhei1101/project-index/blob/4edbde30e15f1c1d7db69e63e5771daef4ef5e6c/docs/interface/IF-6.yaml) の制約「変更していない項目の書き出し」は記載方法を元のまま書き出すと定めているが、往復編集の書き出し（`dump_roundtrip`）はフロー形式の素の文字列の元の記載方法を保っていない。

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理と変更箇所の由来 |
| [タスク一覧](./tasks.yaml) | 工程ごとの状態 |
| [索引のサーバー](./索引のサーバー.mark.md) | 書き出しと検査の計画書 |
