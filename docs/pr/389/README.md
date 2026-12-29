# リビジョンの書き出しに容量と期限の上限を設け、使用しなくなった書き出しを自動で削除する

## 概要

利用者が端末の設定で決めた上限を超えて、リビジョンの書き出し（`state_dir/snapshots`）が増え続けないようにする。
使用しなくなった repo と commit の書き出しを、手で削除しなくても削除する。

## 背景

[Issue #387](https://github.com/shuhei1101/project-index/issues/387) の要望。
`state_dir/snapshots` に書き出しが 2026-12-18 の時点で 27 GB 溜まっていた（repo の作業ツリーごとのフォルダ 37 個・commit のフォルダ 435 個）。
利用者が 24 時間使用していない commit のフォルダ 220 個（13 GB）を手で削除した後も、repo のフォルダ 14 個・17 GB が残っている。

`SnapshotStore._prune`（[src/project_index/features/history/snapshot.py](https://github.com/shuhei1101/project-index/blob/develop/src/project_index/features/history/snapshot.py)）は、書き出した直後に同じ repo のフォルダの commit が `SNAPSHOT_KEEP`（20）を超えた分を削除するのみで、次の点が残る。

- 容量・期限の上限が無い。aituber の作業ツリー 1 つで 20 commit・5.0 GB を持っていた
- 書き出しが無くなった repo（作業ツリーを削除した・配信元を登録から除外した）のフォルダは削除されない
- `SNAPSHOT_KEEP` は定数で、端末の設定で変えられない

関連する Issue:

| Issue | 関係 |
| --- | --- |
| [#386](https://github.com/shuhei1101/project-index/issues/386)（[PR #388](https://github.com/shuhei1101/project-index/pull/388)） | ブランチを指定した文書 1 件の取得を、書き出さずに blob から返却する修正。書き出しの数は減るが、上限と使用しなくなった repo の削除はこの PR に残る |
| [#364](https://github.com/shuhei1101/project-index/issues/364)（[PR #365](https://github.com/shuhei1101/project-index/pull/365)） | `_prune` が削除する順を使用した順（`UseOrder`）に変えた修正。上限と削除の範囲は変えていない |

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理と変更箇所の由来 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書 |
