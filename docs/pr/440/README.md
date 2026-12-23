# 読み込みに失敗した配信元を自動で配信に戻し、検査が改名前の ID を受け取れるようにし、モジュール構成の題名の前置きを削除する

## 概要

エージェントが、索引のサーバーの再起動の後に、一時的な理由で読み込みに失敗した配信元を操作なしで使用できるようにする。
配信元の管理者が、文書の改名を正しく検査できるようにし、開発者が、モジュール構成の設計書を短い題名で参照できるようにする。

## 背景

[Issue #439](https://github.com/shuhei1101/project-index/issues/439) の要望で、次の 3 件をまとめて対応する。

| Issue | 事象 |
| --- | --- |
| [#435](https://github.com/shuhei1101/project-index/issues/435) | 端末の負荷が高い間に再起動すると、配信元の読み込みが時間切れになり、`reload` を呼ぶまで `not_served` のままになる。再起動の反映作業の確認でも検出できない |
| [#438](https://github.com/shuhei1101/project-index/issues/438) | `write_docs` の `rename` で、配信元の検査が改名前の ID を受け取れず、`aliases` を持つ文書を改名できない |
| [#430](https://github.com/shuhei1101/project-index/issues/430) | モジュール構成の設計書の題名に、サブシステム名と分類名の前置きがある |

関連する Issue:

| Issue | 関係 |
| --- | --- |
| [#413](https://github.com/shuhei1101/project-index/issues/413)（[PR #422](https://github.com/shuhei1101/project-index/pull/422)） | 起動時のスクリプトの確認から `git archive` を無くした。失敗した配信元の自動復帰は扱っていない（完了） |
| [knowledge#769](https://github.com/shuhei1101/knowledge/issues/769) | 検査 `knowledge-checks` を改名に対応させる。この PR の変更を常駐サーバーへ反映した後に使用する |
| [#302](https://github.com/shuhei1101/project-index/issues/302)（[PR #303](https://github.com/shuhei1101/project-index/pull/303)） | モジュール構成のサイドバーのグループを、題名の前置きを条件にして作成した（完了） |

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理と変更箇所の由来 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書 |
| [プラグイン](./プラグイン.mark.md) | プラグインの設計書の題名の変更の計画書 |
