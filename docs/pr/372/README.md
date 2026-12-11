# 設計書と管理用の YAML の記載を実際のファイル・処理に合わせる（LAY-73-1・src/files.yaml・MOD-17）

## 概要

フォルダ構成 LAY-73-1 の検証が未分類のファイルを出さず、`check_project` が管理用の YAML に無いファイルを出さず、モジュール構成の単体テストの `mock` 列が既存のテストの差し替えと一致する状態にする。

## 背景

束の親 [Issue #371](https://github.com/shuhei1101/project-index/issues/371) の要望で、次の 3 件を 1 つの作業 PR で行う。どれも設計書・管理用の YAML の記載が、実際のファイル・処理と食い違っている。

| Issue | 背景 |
| --- | --- |
| [#355](https://github.com/shuhei1101/project-index/issues/355) | [PR #354](https://github.com/shuhei1101/project-index/pull/354) で LAY-73-1 を検証したときに、`plugins/project-index/skills/*/SKILL.md` と `typings/ruamel/yaml/*` が未分類として出た。検証は `naming` をフォルダの直下のファイルにだけ適用するため、サブフォルダの中のファイルはどのエントリにも該当しない |
| [#361](https://github.com/shuhei1101/project-index/issues/361) | [PR #350](https://github.com/shuhei1101/project-index/pull/350) で `src/project_index/shared/source_access.py` が入ったときに、`src/files.yaml` へ行が追加されなかった |
| [#367](https://github.com/shuhei1101/project-index/issues/367) | [PR #365](https://github.com/shuhei1101/project-index/pull/365) の reviewer の対象外の逸脱の報告。MOD-17 の `ConvertService.convert` の処理は `run_script_at` を呼び、既存のテストも `run_script_at` を差し替えているが、`mock` 列が `run_script` のまま残っている |

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書 |
