---
name: feedback
description: 今の会話で利用者が AI に伝えた指摘（守ってほしいこと・単語の意味・経緯や判断の理由）を、rule-inject のルール・alias-inject の用語・project-index の文書として登録する。会話の後に、同じ指摘を次の会話で繰り返さずに済むようにしたいときに使用する
---

# 会話の指摘を登録するスキル

## 手順

### 指摘を登録する手順を取得する

文書の MCP で、指摘を登録する手順のエージェントフローを全文で取得する（`filter` は `field: id`・`op: eq`・`values: ["register-feedback"]`）。
文書の MCP につながらない（接続の失敗）ときは、`/project-index:global-setup` を案内して止まる。
該当 0 件か、配信元 `project-index` が無いエラー（`UnknownSourceError`）のときは、管理の MCP の `update` で project-index を更新するよう案内して止まる。
更新済みでも該当 0 件のときは、プラグイン `project-index` の更新を案内して止まる。

呼ぶもの:

- ツール `mcp__plugin_project-index_project-index__search_docs` `{required: [source, outside_scope, filter, view, max_chars, max_chars_per_field], properties: {source: {const: project-index}, outside_scope: {const: true}, view: {const: full}, max_chars: {const: 40000}, max_chars_per_field: {const: 40000}}}`

### 手順を進める

取得した手順の工程を上から進める。
手順が ID で指すほかの文書（`flowchart-metadata-draft` など）は、その工程に着いたときに、同じ引数の `filter` の `values` をその ID にして取得する。
返却された本文に `（残り {n} 文字）` があるときは切られているため、全文を取得できるまで次の工程へ進まない。
質問は AskUserQuestion で、既定値を推奨の選択肢にして聞く。AskUserQuestion を使用できない環境では、番号つきの選択肢を文で示して回答を待つ。
`write_docs` は `mcp__plugin_project-index_project-index__write_docs` で呼ぶ。
