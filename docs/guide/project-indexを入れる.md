# project-indexを入れる

プラグインを入れ、global-setup で端末の設定と起動を用意して、/mcp につなぐ手順

## 前提

- 端末に uv・git・Claude Code がある
- project-index のリポジトリをクローンしてある（`/project-index:global-setup` の引数に渡すパス）

## 手順

<!-- steps -->

1. project-index のリポジトリをマーケットプレイスとして追加する。
   ```text
   /plugin marketplace add shuhei1101/project-index
   ```
2. プラグイン `project-index` をユーザースコープで入れる。
   ```text
   /plugin install project-index@project-index
   ```
   インストールの範囲を聞かれたら、ユーザースコープを選ぶ。
3. `/project-index:global-setup` を実行する。
   引数に project-index のクローンのパスを渡す。省くと聞かれる。
   ```text
   /project-index:global-setup /home/me/repo/project-index
   ```
4. 聞かれた端末の設定の場所に答える。
   既定は `${XDG_CONFIG_HOME:-~/.config}/project-index/settings.yaml`。
5. スキルの最後の応答にある、作った端末の設定のパスと接続の結果を確かめる。
6. Claude Code で `/mcp` を開き、`project-index` につなぎ直す。
7. 配信元を登録する。
   手順は [配信元を配信する](./配信元を配信する.md) の「スキルで登録する」にある。

<!-- /steps -->

## global-setup が用意するもの

| 対象 | 内容 |
| --- | --- |
| 依存 | クローンで `uv sync` を実行する |
| 端末の設定 | 雛形から作る。`version` に project-index のバージョン、`clone` に引数のパス、`sources: []` を持つ |
| Claude Code の env | 端末の設定が既定の場所と違うときだけ、`settings.json` の env に `PROJECT_INDEX_CONFIG` を記載する。env のほかのキーは変えない |
| mdmark の CLI | `PATH` にあるかを確かめる。無いときは、入れると `write_docs` が Markdown の値を点検することと入れ方（`npm install -g https://codeload.github.com/shuhei1101/mdmark/tar.gz/{mdmark_ref}`。`{mdmark_ref}` は端末の設定の `mdmark_ref` で、既定は develop の最新を指す `develop`。Node 24 以降）を案内する。無くても `write_docs` は点検せずに書き込む |
| 起動 | `project-index serve` を切り離して起動する |
| 接続の確認 | `/mcp` につながり、文書の MCP のツールの一覧が返ることを確かめる |

## つなぎ直しが要るとき

スキルがサーバーを起動したセッションだけ、`/mcp` でつなぎ直します。
次のセッションからは、プラグインのフックが落ちているサーバーを起動します（[プラグイン](./コアコンセプト-プラグイン.md)）。

## 2 回目以降

入れ直し・端末の移行・project-index の更新のあとも、同じ `/project-index:global-setup` を実行します。
端末の設定がある場合は、`version` を project-index のバージョンと比べて進め方を決めます。
既にある `sources[]` の行は消えません。

| 比べた結果 | 動き |
| --- | --- |
| 同じ | スキーマで検証し、足りないキーだけを聞いて記載する。端末の設定の場所は聞かない |
| 古い | `project-index migrate --plan` で当てる手順を示し、了承されたら `project-index migrate` で移し替える。当てる前にバックアップを取る |
| 新しい | 端末の設定も env も書き換えず、管理の MCP の `update` で project-index を更新するよう案内して止まる |

移し替えの詳細は [project-indexを更新する](./project-indexを更新する.md) にあります。
