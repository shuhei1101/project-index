# モジュール構成を廃止し、設計書のスキーマを design-schemas/v17.0.0 へ変更する

## 概要

モジュール構成をファイル単位・機能単位とも廃止し、残る設計書を変更後のスキーマに合わせて、変更後の工程を project-index に適用する。

## 背景

[Issue #478](https://github.com/shuhei1101/project-index/issues/478) の要望。
[knowledge#804](https://github.com/shuhei1101/knowledge/pull/804) が設計書のスキーマを、[ai-monitor#4261](https://github.com/shuhei1101/ai-monitor/pull/4261) が工程を変更した。
[rule-inject#293](https://github.com/shuhei1101/rule-inject/issues/293) で試行し、全リポジトリへの展開を[利用者が承認した](https://github.com/shuhei1101/rule-inject/pull/300#discussion_r5093966264)。
機能単位の設計書の廃止は、[利用者の指示](https://github.com/shuhei1101/project-index/pull/479#issuecomment-8213744309)による。

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理・影響調査の結果・変更箇所の由来 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書（配信元の設定・設計書の移行・反映作業を含む） |
| [プラグイン](./プラグイン.mark.md) | プラグインの計画書 |
