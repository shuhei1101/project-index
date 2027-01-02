# project-index

文書とソースコードの索引・検索・書き込みを提供するサービス。

## 開発ルール

| 区分 | ルール |
| --- | --- |
| 構成 | `src/project_index/` は、索引のサーバー（文書の MCP・管理の MCP・読み取り API・端末の設定の API） |
| 構成 | `plugins/project-index/` は、プラグイン（`.mcp.json`・フック・スキル） |
| 構成 | `templates/` は、配信元の設定・端末の設定の雛形 |
| 構成 | `content/prompts/` は、MCP の instructions とツールの説明のプロンプト |
| ドキュメント | 設計書は [docs/](./docs/)、Schema は [schemas/](./schemas/) にある。着手前に、該当する文書を project-index で検索して参照する |
| ドキュメント | 使い方は [Project Index を導入する](./docs/guide/導入/guide-setup-install.yaml) から始まる機能ごとの手順書、ツール・API・CLI・設定のキーは [docs/interface/](./docs/interface/) と [設定: 索引のサーバー](./docs/config/CFG-1.yaml) にある |
