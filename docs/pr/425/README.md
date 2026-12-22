# nav の auto に folder_depth を追加し、mdmark v0.16.0 へ追従し、モジュール構成を別名の照合から除外する

## 概要

配信元の管理者が、サイドバーのフォルダの group の階層数の上限を `project-index.yaml` に設定できるようにする。
mdmark v0.16.0 の配布物へ追従し、モジュール構成の設計書を alias-inject の照合の対象から除外する。

## 背景

[Issue #424](https://github.com/shuhei1101/project-index/issues/424) の要望。次の 3 件をまとめて対応する。

| Issue | 現状 |
| --- | --- |
| [#408](https://github.com/shuhei1101/project-index/issues/408) | [shuhei1101/dev-docs#466](https://github.com/shuhei1101/dev-docs/pull/466) で、画面が管理用の YAML の行の文書もフォルダごとの group に分けるようになった。共通のフォルダから 5〜8 階層になる配信元があるが、階層数の上限を指定するキーが無い |
| [#420](https://github.com/shuhei1101/project-index/issues/420) | `mdmark-version.ini` と `mdmark.config.yaml` の `version` が無い。設計書 LIB-7 は v0.10.0 を最新と記載している |
| [#421](https://github.com/shuhei1101/project-index/issues/421) | モジュール構成の題名は同じ名前が複数になり、題名から設計書を特定できない。[shuhei1101/knowledge#742](https://github.com/shuhei1101/knowledge/pull/742) で、モジュール構成の行に `alias_type` を記載しない決まりが規約『ドキュメント管理』に追加された |

進行中の [#422](https://github.com/shuhei1101/project-index/pull/422)（起点 [#413](https://github.com/shuhei1101/project-index/issues/413)）は、端末の設定のキーを追加する場合に、同じ `docs/guide/設定.md`・CFG-1・MOD-67 を変更する。

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理と変更箇所の由来 |
| [索引のサーバー](./索引のサーバー.mark.md) | 配信元の設定・端末の設定・配信の設定の計画書 |
| [プラグイン](./プラグイン.mark.md) | スキル global-setup の計画書 |
