# Project Index

文書とソースコードの索引・検索・書き込みを提供するサービス。

[使い方](./docs/guide/配信元/guide-source-register.yaml) ・ [導入](./docs/guide/導入/guide-setup-install.yaml) ・ [変更履歴](./docs/guide/変更履歴.md)

```mermaid
flowchart LR
  register[フォルダを<br>配信元に登録する] --> ask[Claude Code に<br>検索を依頼する]
  ask --> search[タグ・種類・本文の単語で<br>規約や設計書を検索する]
  search --> read[必要な部分のみを<br>参照する]
```

## 主な機能

- [文書を検索する](./docs/guide/文書の検索と書き込み/guide-document-search.yaml): 複数のリポジトリの規約・設計書・ソースコードを、タグ・種類・本文の単語で検索し、関連をたどれる
- [文書を書き込む](./docs/guide/文書の検索と書き込み/guide-document-write.yaml): スキーマの検査に合格した変更のみを書き込める
- [フォルダを登録する](./docs/guide/配信元/guide-source-register.yaml): 名前・概要文・タグの案を確認しながら、検索の対象に追加できる
- [作業場所ごとに権限を分ける](./docs/guide/配信元/guide-source-scope.yaml): 参照と書き込みを許可する作業場所を、配信元ごとに設定できる
- [会話の指摘を登録する](./docs/guide/会話の指摘/guide-feedback-register.yaml): Claude Code に伝えた指摘を、次の会話から参照させられる

## 仕組み

```mermaid
flowchart LR
  user([利用者])

  subgraph pc[利用者の端末]
    cc[Claude Code]
    docs[dev-docs の画面]
    server[Project Index のサーバー]
    settings[(端末の設定)]
    sources[(配信元の文書)]
  end

  admin([配信元の管理者])

  user -->|検索と書き込みを依頼する| cc
  user -->|画面を開く| docs
  cc -->|MCP で呼び出す| server
  docs -->|API で文書を取得する| server
  server -->|配信元の一覧を読み込む| settings
  server -->|検索・検査・書き込みをする| sources
  sources ---|管理する| admin
```

## 導入

Claude Code で実行してください。

```text
/plugin marketplace add shuhei1101/project-index
/plugin install project-index@project-index
/project-index:global-setup
```

前提と詳しい手順は [Project Index を導入する](./docs/guide/導入/guide-setup-install.yaml) を参照してください。

## ドキュメント

| タブ | 内容 |
| --- | --- |
| [使い方](./docs/guide/導入/guide-setup-install.yaml) | 導入・配信元・文書の検索と書き込み・会話の指摘の手順書 |
| [設計書](./docs/architecture/ARCH-1.yaml) | アーキテクチャ図・シナリオ・インターフェース定義などの設計書 |
| [リファレンス](./docs/config/CFG-1.yaml) | 設定のキーと、MCP ツール・HTTP の API・CLI |
