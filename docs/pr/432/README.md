# 使い方を機能ごとの手順書に、リファレンスを設計書に置き換える

## 概要

開発ドキュメントサーバー（dev-docs）で project-index を開いた人が、機能ごとの手順書で操作し、設計書で MCP・API・CLI・設定のキーを調べられるようにする。

## 背景

[Issue #412](https://github.com/shuhei1101/project-index/issues/412) の要望。
`docs/guide/` と `project-index.yaml` の `nav.tabs` が、knowledge の規約『開発ドキュメントのナビゲーション』（`dev-docs-navigation`）の `guide-01`・`tab-01` に反しており、[PR #411](https://github.com/shuhei1101/project-index/pull/411) がスコープ外とした。
同じ規約に対応した前例に、[rule-inject の PR #286](https://github.com/shuhei1101/rule-inject/pull/286) と [alias-inject の PR #183](https://github.com/shuhei1101/alias-inject/pull/183) がある。

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理・ページごとの移動先・公開サイトの扱い・変更箇所の由来 |
| [索引のサーバー](./索引のサーバー.mark.md) | 手順書の配信と変換・組み込みの配信元・設計書への移動・公開サイトの停止の計画書 |
| [プラグイン](./プラグイン.mark.md) | スキルが取得する手順の移動の計画書 |
| [反映作業](./反映作業/index.yaml) | GitHub Pages の配信の停止（マージの前）・索引のサーバーの更新と再起動（マージの後） |
