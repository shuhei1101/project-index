# 書き込みの API で、1,000 件の文書の作成・置き換えを 1 回の要求・1 つのコミットで行えるようにする

## 概要

書き込みの API（`POST /sources/{source}/commits`）を呼び出すサーバーが、1,000 件の文書の作成・置き換えを 1 回の要求で送信し、1 つのコミットとしてプッシュできるようにする。

## 背景

[Issue #407](https://github.com/shuhei1101/project-index/issues/407) の要望。
aituber は、アセットを最大 1,000 件規模でまとめて登録・修正する機能（[shuhei1101/aituber#654](https://github.com/shuhei1101/aituber/issues/654)、作業 PR は [shuhei1101/aituber#675](https://github.com/shuhei1101/aituber/pull/675)）を追加する。
書き込みの API は 1 回 50 件までのため、1,000 件は 20 回のコミットに分かれる。
上限のみを広げると期限を超えることを、[aituber の PoC](https://github.com/shuhei1101/aituber/pull/677) が計測している。

関連する Issue:

| Issue | 関係 |
| --- | --- |
| [#252](https://github.com/shuhei1101/project-index/issues/252)（[PR #256](https://github.com/shuhei1101/project-index/pull/256)） | 書き込みの API の追加 |
| [#375](https://github.com/shuhei1101/project-index/issues/375)（[PR #376](https://github.com/shuhei1101/project-index/pull/376)） | 複数の文書の検査の起動をまとめた変更。件数の上限・ファイルの置き換え・取り消しは扱っていない |
| [#399](https://github.com/shuhei1101/project-index/issues/399)（[PR #405](https://github.com/shuhei1101/project-index/pull/405)） | 常駐サーバーのメモリの上限。進行中 |

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理と変更箇所の由来 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書 |
