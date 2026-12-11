# module

クラス・関数・データモデルの分割と依存

## 目次

<!-- table: {"kind": "data"} -->

| ページ | 概要 |
| --- | --- |
| [索引のサーバー / パッケージ](./MOD-1.yaml) | 索引のサーバーの Python パッケージ `project_index` のファイルの並びと、パッケージ全体の決まり。 |
| [プラグイン / 配布](./MOD-2.yaml) | Claude Code のプラグイン project-index と、それを掲載するマーケットプレースのファイルの並び。 |
| [索引のサーバー / 入口 / __main__.py](./MOD-3.py.yaml) | `project-index` コマンドの引数の組み立てと main。 |
| [プラグイン / ツール実行前のフック / pre_tool_use.py](./MOD-4.py.yaml) | PreToolUse のフック。文書の MCP のツールの入力に `cwd`・`session_id`・`agent_id` を上書きで入れ、`updatedInput` で返す。 |
| [プラグイン / セッション開始のフック / session_start.py](./MOD-5.py.yaml) | SessionStart のフック。ポートにつながらなければ `project-index serve` を切り離して起動し、つながれば文脈を入れず、`/clear`・圧縮のときだけ `POST /_admin/session-start` で返却済みの記録の削除を依頼する。 |
| [索引のサーバー / 入口 / __init__.py](./MOD-6.py.yaml) | インストール済みのパッケージからバージョンを引くときの配布名。 |
| [索引のサーバー / 権限と作業場所 / service.py](./MOD-7.py.yaml) | MCP の引数からの読み書きする場所の解決。 |
| [索引のサーバー / 権限と作業場所 / workplace.py](./MOD-356-23.py.yaml) | 作業場所からの使用できる配信元と権限。 |
| [索引のサーバー / 権限と作業場所 / types.py](./MOD-8.py.yaml) | 配信元の権限・作業場所・読み書きする場所・権限のレベルの型。 |
| [索引のサーバー / 管理 / render.py](./MOD-9.py.yaml) | 管理の MCP の `format: markdown` の応答の文を組み立てる。値は service.py の結果をそのまま使い、計算しない。 |
| [索引のサーバー / 管理 / service.py](./MOD-10.py.yaml) | 管理の MCP の `status`・`reload` の中身。 |
| [索引のサーバー / 管理 / candidate.py](./MOD-356-20.py.yaml) | 配信元の設定のファイルの検索と、端末の設定によらない配信元の組み立て。 |
| [索引のサーバー / 管理 / check_project.py](./MOD-356-21.py.yaml) | 管理の MCP の `check_project` の中身。 |
| [索引のサーバー / 管理 / try_convert.py](./MOD-356-22.py.yaml) | 管理の MCP の `try_convert` の中身。 |
| [索引のサーバー / 管理の操作 / types.py](./MOD-11.py.yaml) | 管理の MCP の `status`・`reload`・`check_project`・`try_convert` の要求と結果の型。 |
| [索引のサーバー / 変更 / compare.py](./MOD-12.py.yaml) | 変わったキー・差分の行・語の出現数の比べ方。 |
| [索引のサーバー / 変更 / render.py](./MOD-13.py.yaml) | `list_changes` の結果の Markdown。 |
| [索引のサーバー / 変更 / service.py](./MOD-14.py.yaml) | `list_changes` の起点と、要求の確認・量の上限。 |
| [索引のサーバー / 変更 / sides.py](./MOD-356-35.py.yaml) | 比べる前と後の文書と語の増減の組み立て。 |
| [索引のサーバー / 変更 / items.py](./MOD-356-36.py.yaml) | 変更の項目の組み立て。 |
| [索引のサーバー / 変更 / types.py](./MOD-15.py.yaml) | `list_changes` の要求と結果の型。 |
| [索引のサーバー / 変換 / decisions.py](./MOD-16.py.yaml) | 配信元の `decisions.folders` から検討事項の文書を探す。 |
| [索引のサーバー / 変換 / service.py](./MOD-17.py.yaml) | `converters[]` の実行と結果のキャッシュ。 |
| [索引のサーバー / 変換 / types.py](./MOD-18.py.yaml) | 変換の結果と変換の失敗のデータモデル。 |
| [索引のサーバー / 説明 / render.py](./MOD-19.py.yaml) | `describe` の結果の Markdown。 |
| [索引のサーバー / 説明 / service.py](./MOD-20.py.yaml) | `describe` の使える配信元・説明書と種類・種類のスキーマ。 |
| [索引のサーバー / 説明 / source_checks.py](./MOD-21.py.yaml) | 配信元ごとの検査（同期のずれ・エイリアスのキーの違反・`nav` の警告）の結果を持ち、`describe` の警告に渡す。 |
| [索引のサーバー / 説明 / types.py](./MOD-22.py.yaml) | `describe` の要求と結果の型。 |
| [索引のサーバー / 説明 / warnings.py](./MOD-23.py.yaml) | 引数なしの `describe` に添える警告（使える配信元の同期のずれ・古い設定と、配信していない配信元）。 |
| [索引のサーバー / 文書のストア / aliases.py](./MOD-24.py.yaml) | エイリアスのキーの検証と、用語の収集・照合。 |
| [索引のサーバー / 文書のストア / fields.py](./MOD-25.py.yaml) | メタデータの解決と、参照の欠けの確認。 |
| [索引のサーバー / 文書のストア / field_paths.py](./MOD-356-10.py.yaml) | 項目のパスの解釈と、項目の値の取得。 |
| [索引のサーバー / 文書のストア / field_write.py](./MOD-356-11.py.yaml) | 項目の値の設定と削除。 |
| [索引のサーバー / 文書のストア / ref_paths.py](./MOD-356-12.py.yaml) | 参照の型の項目のパスの解決と、配列の項目の解決。 |
| [索引のサーバー / 文書のストア / indexable.py](./MOD-26.py.yaml) | たどるフォルダと、載せるファイルの判定。 |
| [索引のサーバー / 文書のストア / loader.py](./MOD-27.py.yaml) | ファイルの収集と、ファイルからの文書の作成。 |
| [索引のサーバー / 文書のストア / schema.py](./MOD-28.py.yaml) | 配信元が起動時に読んだ行のスキーマと、`records` の行のスキーマ。 |
| [索引のサーバー / 文書のストア / store.py](./MOD-29.py.yaml) | 読む場所ごとの文書の読み込みと、ID の引き当て・種類のスキーマ・文書の場所。 |
| [索引のサーバー / 文書のストア / pages.py](./MOD-356-1.py.yaml) | 文書のページのパスと、パスや ID からの文書の引き当て。 |
| [索引のサーバー / 文書のストア / sync.py](./MOD-356-2.py.yaml) | メタデータのずれの確かめ。 |
| [索引のサーバー / 文書のストア / revision_cache.py](./MOD-356-3.py.yaml) | `ref` を持つ読む場所の commit のファイルの一覧と、ファイルごとの読み込みの結果のキャッシュ。 |
| [索引のサーバー / 文書のストア / file_cache.py](./MOD-356-4.py.yaml) | `ref` の無い読む場所のファイルごとの読み込みの結果のキャッシュ。 |
| [索引のサーバー / 文書のストア / worktree_walks.py](./MOD-356-5.py.yaml) | ワークツリーごとのたどった結果と排他。 |
| [索引のサーバー / 文書のストア / revision_loads.py](./MOD-356-6.py.yaml) | リビジョンの読み込みの結果と文書のページの索引の保持。 |
| [索引のサーバー / 文書のストア / sqlite_documents.py](./MOD-356-7.py.yaml) | SQLite の表の行の文書の読み込みと、ファイルの行の結果へのつなぎ。 |
| [索引のサーバー / 文書のストア / schema_cache.py](./MOD-356-8.py.yaml) | 種類のスキーマのキャッシュ。 |
| [索引のサーバー / 文書のストア / dates_cache.py](./MOD-356-9.py.yaml) | Git の配信元のファイルの日時のキャッシュ。 |
| [索引のサーバー / 文書のストア / types.py](./MOD-30.py.yaml) | 文書・読み込みの誤りと結果・同期のずれ・エイリアスの型。 |
| [索引のサーバー / 履歴 / query.py](./MOD-31.py.yaml) | git によるリビジョンの解決・一覧・変わったファイル・ファイルの日時・ワークツリーの一覧。 |
| [索引のサーバー / 履歴 / snapshot.py](./MOD-32.py.yaml) | リビジョンの書き出し。 |
| [索引のサーバー / 履歴 / blob.py](./MOD-171-1.py.yaml) | commit の blob の内容を書き出さずに読む `git cat-file --batch` の読み取り。 |
| [索引のサーバー / 履歴 / types.py](./MOD-33.py.yaml) | リビジョン・変わったファイル・ファイルの日時・commit・ワークツリーの型。 |
| [索引のサーバー / 再起動と更新 / control.py](./MOD-34.py.yaml) | 再起動の要求を受けて uvicorn を止め、止まった後に `run_serve` が同じプロセスを置き換えるかを持つ。 |
| [索引のサーバー / 再起動と更新 / types.py](./MOD-35.py.yaml) | 管理の MCP の `restart`・`update` の結果の型と定数。 |
| [索引のサーバー / 再起動と更新 / update.py](./MOD-36.py.yaml) | 端末の設定の `clone` を `git pull --ff-only`・`uv sync` で更新し、新しいコードで移し替えの要否を確かめて、要らなければ再起動を要求する。 |
| [索引のサーバー / 設定の移し替え / service.py](./MOD-37.py.yaml) | `project-index migrate` の対象を決め、当てる手順を求め、バックアップを取ってから 1 回だけ書き込む。動いているサーバーには反映しない。 |
| [索引のサーバー / 設定の移し替え / steps.py](./MOD-38.py.yaml) | パッケージに入れた移し替えの手順を読み、メモリの上の YAML に 1 つずつ当てる。ファイルには書かない。 |
| [索引のサーバー / 設定の移し替え / types.py](./MOD-39.py.yaml) | `project-index migrate` の手順・対象・例外の型と終了コード。 |
| [索引のサーバー / プロンプトの文書の変換 / cli.py](./MOD-40.py.yaml) | `project-index prompt-doc` の処理。標準入力を変換して標準出力に出し、失敗を終了コードにする。 |
| [索引のサーバー / プロンプトの文書の変換 / markdown.py](./MOD-41.py.yaml) | プロンプトの YAML を読み、変数の表・テンプレート・例の組のセクションを持つ mdmark の Markdown にする。 |
| [索引のサーバー / プロンプトの文書の変換 / render.py](./MOD-42.py.yaml) | プロンプトの部品を Jinja2 で描画する処理。 |
| [索引のサーバー / プロンプトの文書の変換 / traced.py](./MOD-356-37.py.yaml) | 変数の値の出どころの追跡と、Jinja2 の環境の組み立て。 |
| [索引のサーバー / プロンプトの文書の変換 / runtime.py](./MOD-43.py.yaml) | サーバーが起動のときに `content/prompts/` のプロンプトの YAML を読んで検査し、MCP の instructions・ツールの description を描画する。画面用のマーカーは付けない。 |
| [索引のサーバー / プロンプトの文書の変換 / types.py](./MOD-44.py.yaml) | `project-index prompt-doc` が読むプロンプトの YAML のモデルと、描画の結果・例外の型。モデルは変換に使うキーだけを持ち、他のキーは読み捨てる。サーバーが起動のときに読むプロンプトの違反の型も持つ。 |
| [索引のサーバー / 関連 / graph.py](./MOD-45.py.yaml) | 関連の取り出しとたどり。 |
| [索引のサーバー / 関連 / render.py](./MOD-46.py.yaml) | `trace_related` の結果の Markdown。 |
| [索引のサーバー / 関連 / service.py](./MOD-47.py.yaml) | `trace_related` の関連のたどりと関連の候補。 |
| [索引のサーバー / 関連 / suggest.py](./MOD-48.py.yaml) | 関連の候補の提案。 |
| [索引のサーバー / 関連 / types.py](./MOD-49.py.yaml) | `trace_related` の要求と結果の型。 |
| [索引のサーバー / 検索 / body_parts.py](./MOD-50.py.yaml) | 本文の切り出し。 |
| [索引のサーバー / 検索 / cursor.py](./MOD-51.py.yaml) | 続きのカーソルの作成と解読。 |
| [索引のサーバー / 検索 / fields.py](./MOD-52.py.yaml) | 項目の値・計算項目・使える項目・見出しの行。 |
| [索引のサーバー / 検索 / filters.py](./MOD-53.py.yaml) | 条件の照合・語の照合・正規表現・比べる値の解釈。 |
| [索引のサーバー / 検索 / filter_check.py](./MOD-356-32.py.yaml) | 条件の木の確認。 |
| [索引のサーバー / 検索 / search_exclude.py](./MOD-356-33.py.yaml) | `search_exclude` の条件の確認と照合。 |
| [索引のサーバー / 検索 / render.py](./MOD-54.py.yaml) | `search_docs` の結果の Markdown。 |
| [索引のサーバー / 検索 / service.py](./MOD-55.py.yaml) | `search_docs` の起点と、絞り込み・量の上限。 |
| [索引のサーバー / 検索 / items.py](./MOD-356-29.py.yaml) | 検索の結果の項目の組み立てと、量の上限への収め方。 |
| [索引のサーバー / 検索 / ordering.py](./MOD-356-30.py.yaml) | 検索の結果の並べ替えと集計。 |
| [索引のサーバー / 検索 / load_targets.py](./MOD-356-31.py.yaml) | 読む場所ごとの文書の読み込みと、読めなかった理由の通知。 |
| [索引のサーバー / 検索 / snippets.py](./MOD-56.py.yaml) | 行の分割・抜粋の検索・当たった行の数・一致した箇所の抜き出し。 |
| [索引のサーバー / 検索 / terms.py](./MOD-57.py.yaml) | 用語の一覧と、その Markdown。 |
| [索引のサーバー / 検索 / types.py](./MOD-58.py.yaml) | `search_docs`・用語の一覧の要求と結果の型。 |
| [索引のサーバー / 会話の記録 / store.py](./MOD-59.py.yaml) | 会話キーごとの返却済み・前回読んだ内容・閲覧と編集の SQLite への記録と読み出し。 |
| [索引のサーバー / 会話の記録 / types.py](./MOD-60.py.yaml) | 会話の記録の会話キー・前回読んだ内容・閲覧と編集の記録の型。 |
| [索引のサーバー / 起動 / routes/session_start.py](./MOD-61.py.yaml) | `POST /_admin/session-start` のルート。 |
| [索引のサーバー / セッションの開始 / service.py](./MOD-62.py.yaml) | `/clear`・圧縮の後に、その会話の返却済みの記録を削除する。 |
| [索引のサーバー / セッションの開始 / types.py](./MOD-63.py.yaml) | `POST /_admin/session-start` の本文と応答の型と、返却済みの記録を削除する理由。 |
| [索引のサーバー / 端末の設定 / query.py](./MOD-64.py.yaml) | 端末の設定の場所・読み込みと検証・待ち受けのポート。 |
| [索引のサーバー / 起動 / routes/settings.py](./MOD-65.py.yaml) | 端末の設定のルーター（`GET`・`PUT`・`POST /settings/sources`）。 |
| [索引のサーバー / 端末の設定 / service.py](./MOD-66.py.yaml) | `sources[]` の保存。 |
| [索引のサーバー / 端末の設定 / types.py](./MOD-67.py.yaml) | 端末の設定と、端末の設定の API の `sources[]` の要求と結果、配信元の状態の型。 |
| [索引のサーバー / 配信元 / merge.py](./MOD-68.py.yaml) | 設定の YAML のマージ。 |
| [索引のサーバー / 配信元 / registry.py](./MOD-69.py.yaml) | 配信する配信元の一覧と再読み込み。 |
| [索引のサーバー / 配信元 / row_waiters.py](./MOD-356-18.py.yaml) | 端末の設定の行ごとの読み込みの進み具合と、読み込みを待つ要求。 |
| [索引のサーバー / 配信元 / reload_rows.py](./MOD-356-19.py.yaml) | 端末の設定の行の読み直しと、行 1 つの読み込み。 |
| [索引のサーバー / 配信元 / service.py](./MOD-70.py.yaml) | 配信元の読み込み。 |
| [索引のサーバー / 配信元 / config_check.py](./MOD-356-13.py.yaml) | 配信元の設定の検証と、違反の範囲ごとの分類。 |
| [索引のサーバー / 配信元 / row_check.py](./MOD-356-14.py.yaml) | 文書の行 1 つ分の検証とスキーマのファイルの確認。 |
| [索引のサーバー / 配信元 / script_check.py](./MOD-356-15.py.yaml) | 配信元のスクリプトのファイルの確認。 |
| [索引のサーバー / 配信元 / direct_commit_config.py](./MOD-356-16.py.yaml) | 端末の設定の直コミットの確認と、直コミットの作業場所の付与。 |
| [索引のサーバー / 配信元 / assemble.py](./MOD-356-17.py.yaml) | 設定の YAML の読み込みと配信元の組み立て。 |
| [索引のサーバー / 配信元 / types.py](./MOD-71.py.yaml) | 配信元の設定・文書の行・スクリプト・配信中の配信元の型。 |
| [索引のサーバー / 検査 / markdown.py](./MOD-72.py.yaml) | スキーマで Markdown と宣言したキーのうち操作で変えた値を mdmark の点検に通し、描画時の書き方の警告を違反にする。 |
| [索引のサーバー / 検査 / rules.py](./MOD-73.py.yaml) | スキーマ・ID の形・関連の種類の検査。 |
| [索引のサーバー / 検査 / scripts.py](./MOD-74.py.yaml) | `validators[]` の出力の解釈。 |
| [索引のサーバー / 検査 / service.py](./MOD-75.py.yaml) | 検査をまとめて通す処理と、読み取りの結果のキャッシュ。 |
| [索引のサーバー / 読み取り API / nav.py](./MOD-76.py.yaml) | `nav` の `auto` の当たる文書の数・`filter` の検証・警告（管理の MCP と配信元の説明が使う）。タブとサイドバーの組み立ては dev-docs の画面のサーバーが持つ。 |
| [索引のサーバー / 読み取り API / paths.py](./MOD-77.py.yaml) | 読み取り API が読む場所。 |
| [索引のサーバー / 読み取り API / search.py](./MOD-78.py.yaml) | 語での検索。 |
| [索引のサーバー / 読み取り API / types.py](./MOD-79.py.yaml) | 読み取り API の要求と応答のデータモデル。 |
| [索引のサーバー / 書き込み / apply.py](./MOD-80.py.yaml) | 項目の操作の適用。 |
| [索引のサーバー / 書き込み / columns.py](./MOD-356-24.py.yaml) | 共通のキーの列名への読み替えと、指定したキーへの戻し。 |
| [索引のサーバー / 書き込み / array_keys.py](./MOD-356-25.py.yaml) | 配列の要素の指定の展開。 |
| [索引のサーバー / 書き込み / text_edits.py](./MOD-356-26.py.yaml) | 文字列の項目の置き換えと本文の適用。 |
| [索引のサーバー / 書き込み / ids.py](./MOD-81.py.yaml) | `ids.format` からの ID の生成。 |
| [索引のサーバー / 書き込み / locks.py](./MOD-82.py.yaml) | 配信元ごとの書き込みの排他。 |
| [索引のサーバー / 書き込み / placement.py](./MOD-83.py.yaml) | 新しい文書の配置先。 |
| [索引のサーバー / 書き込み / service.py](./MOD-84.py.yaml) | `write_docs`・`delete_docs` の操作の適用・検査・書き換えと、バージョンの確かめ。 |
| [索引のサーバー / 書き込み / types.py](./MOD-85.py.yaml) | `write_docs`・`delete_docs` の要求と結果の型。 |
| [索引のサーバー / 書き込み / commit_types.py](./MOD-356-27.py.yaml) | 書き込みの API の直コミットの要求と結果の型。 |
| [索引のサーバー / 履歴 / git.py](./MOD-86.py.yaml) | git の実行と、リポジトリの直下の解決。 |
| [索引のサーバー / スクリプトの実行 / mdmark.py](./MOD-87.py.yaml) | mdmark の CLI の `check --text -` で Markdown の文字列を点検し、出力をずれの並びにする。 |
| [索引のサーバー / 共通 / child_process.py](./MOD-88.py.yaml) | 子プロセスの制限時間つきの実行と、実行できるかの確認。 |
| [索引のサーバー / 起動 / main.py](./MOD-89.py.yaml) | `project-index serve` の部品の配線と待ち受け。 |
| [索引のサーバー / 起動 / app.py](./MOD-90.py.yaml) | ルートと MCP のマウントをまとめたアプリの組み立て。 |
| [索引のサーバー / 起動 / error_handlers.py](./MOD-91.py.yaml) | 例外の problem+json への変換。 |
| [索引のサーバー / 起動 / lifespan.py](./MOD-92.py.yaml) | MCP のセッションの管理と、記録の削除。 |
| [索引のサーバー / 文書のMCP / admin.py](./MOD-93.py.yaml) | 管理の MCP の組み立て（ツールの登録）。 |
| [索引のサーバー / 文書のMCP / docs.py](./MOD-94.py.yaml) | 文書の MCP の組み立て（ツールの登録）。 |
| [索引のサーバー / 文書のMCP / result.py](./MOD-95.py.yaml) | ツールの結果・エラーの変換と、2 つの MCP のツール名とプロンプトの ID。 |
| [索引のサーバー / 共通 / origin.py](./MOD-96.py.yaml) | 端末の設定の API への、ブラウザからの別のオリジンの書き込みの確認。 |
| [索引のサーバー / 共通 / api_model.py](./MOD-97.py.yaml) | 読み取り API の DTO の基底（キーは camelCase）。 |
| [索引のサーバー / 共通 / deadline.py](./MOD-129.py.yaml) | 1 回のツールの呼び出しの書き込みの期限・応答の上限と、取り消しの合図。 |
| [索引のサーバー / 共通 / background.py](./MOD-147-1.py.yaml) | 要求の応答中に裏の検査と書き出しが使用する時間を抑える関所。 |
| [索引のサーバー / 共通 / runtime.py](./MOD-236-1.py.yaml) | 文書の MCP・読み取り API と管理の MCP の専用の実行スロットと、稼働中の記録。 |
| [索引のサーバー / 共通 / errors.py](./MOD-98.py.yaml) | `ProjectIndexError` と、MCP・読み取り API が返すエラーの階層。 |
| [索引のサーバー / 共通 / commit_errors.py](./MOD-356-34.py.yaml) | 直コミットのエラーの階層。 |
| [索引のサーバー / 共通 / files.py](./MOD-99.py.yaml) | 一時ファイルからのファイルの置き換え。 |
| [索引のサーバー / 共通 / hashing.py](./MOD-100.py.yaml) | 内容のハッシュ（文書のバージョン）。 |
| [索引のサーバー / 共通 / lru.py](./MOD-356-39.py.yaml) | 件数の上限を超えたら使用した順の古いキーから捨てる辞書。 |
| [索引のサーバー / 共通 / paths.py](./MOD-101.py.yaml) | 作業場所の glob の照合とパスの正規化。 |
| [索引のサーバー / 共通 / narrowing.py](./MOD-128.py.yaml) | YAML・JSON から読んだ値の辞書・配列への絞り込み。 |
| [索引のサーバー / 共通 / schema_check.py](./MOD-102.py.yaml) | JSON Schema の違反を、項目のパスつきの `Violation` にする。 |
| [索引のサーバー / 共通 / version.py](./MOD-103.py.yaml) | 動いているプロセスが起動した時点の project-index のバージョン。 |
| [索引のサーバー / 共通 / yaml_io.py](./MOD-104.py.yaml) | YAML の読み込みと、往復編集の読み書き。 |
| [索引のサーバー / 共通 / exit_codes.py](./MOD-352-1.py.yaml) | `project-index` のコマンドが返却する終了コード。 |
| [索引のサーバー / 共通 / schema_refs.py](./MOD-352-3.py.yaml) | JSON Schema の `$ref` の参照先の中身での置き換え。 |
| [索引のサーバー / 共通 / logger.py](./MOD-347-1.py.yaml) | ログを JSON Lines の 1 行にするフォーマッタと、モジュールごとのロガーの取得。 |
| [索引のサーバー / 共通 / settings.py](./MOD-347-2.py.yaml) | 環境変数と端末の設定の値を優先順位つきで重ねる Settings。 |
| [索引のサーバー / 共通 / child_env.py](./MOD-347-3.py.yaml) | 子プロセスへ引き継ぐ環境変数の組み立て。 |
| [索引のサーバー / スクリプトの実行](./MOD-105.yaml) | 外部のコマンド（mdmark の CLI）を子プロセスで呼び出し、結果を変換する。 |
| [索引のサーバー / 会話の記録](./MOD-106.yaml) | 会話キー（`session_id`・`agent_id`）ごとに、返した文書の ID とバージョン・本文を返した時点の内容・閲覧と編集を `state_dir` の SQLite に記録する。 |
| [索引のサーバー / 入口](./MOD-107.yaml) | `project-index` コマンドの起点。引数を読み、バージョン・ヘルプを出すか、サブコマンドの処理へ渡す。 |
| [索引のサーバー / 共通](./MOD-108.yaml) | どの分類からも使う例外の階層・YAML の読み書き・内容のハッシュ・パスの照合・子プロセスの実行・終了コード・スキーマの参照の解決と、端末の設定の API への書き込みの要求のオリジンの確認。 |
| [索引のサーバー / 変換](./MOD-109.yaml) | `converters[]` を指す種類の文書を、配信元のスクリプトで Markdown にし、結果をキャッシュする。 |
| [索引のサーバー / 変更](./MOD-110.yaml) | `list_changes` の処理。区間（commit・日時・ブランチ・タグ）か、この会話で前回読んだ時点から今までに変わった文書・変わったキー・差分の行を返す。 |
| [索引のサーバー / 履歴](./MOD-111.yaml) | git を子プロセスで呼び、リビジョン（ブランチ・タグ・commit・日時）の解決・一覧・変わったファイル・ファイルの日時を返す。 |
| [索引のサーバー / 文書のMCP](./MOD-112.yaml) | 文書の MCP（`/mcp`）と管理の MCP（`/_admin/mcp`）の組み立て。 |
| [索引のサーバー / 文書のストア](./MOD-113.yaml) | 配信元の `documents[]` の行ごとにファイルを集め、ファイルか `records` の要素を 1 件の文書にして、メタデータ・バージョン・日時を付けて返す。 |
| [索引のサーバー / 書き込み](./MOD-114.yaml) | `write_docs`・`delete_docs` の処理。操作を全て当てた後の文書を検査に通し、通ったときだけ作業ツリー（Git 管理外の配信元はそのフォルダ）のファイルを書き換える。 |
| [索引のサーバー / 検査](./MOD-115.yaml) | 文書を種類のスキーマ・`ids.format`・`related.types`・配信元の `validators[]` で検査し、違反の並びを返す。 |
| [索引のサーバー / 検索](./MOD-116.yaml) | `search_docs` の処理。条件の木で文書を絞り、並べ替え・集計・量の上限をかけて、指定した項目だけを返す。 |
| [索引のサーバー / 権限と作業場所](./MOD-117.yaml) | 作業場所（`cwd`）と配信元の `scope` を照らして使える配信元と権限を決め、MCP の引数（`source`・`ref`・`worktree`）から読み書きする場所を解く。 |
| [索引のサーバー / 端末の設定](./MOD-118.yaml) | 端末の設定 `settings.yaml` をスキーマで検証して読み、端末の設定の API に送られた `sources[]` を、他のキーとコメントを保って書き換える。 |
| [索引のサーバー / 説明](./MOD-119.yaml) | `describe` の処理。引数の数で、今の作業場所から使える配信元の一覧・配信元の説明書と種類の一覧・種類のスキーマを返す。 |
| [索引のサーバー / 起動](./MOD-120.yaml) | `project-index serve` と `project-index migrate` の処理。端末の設定と配信元を読み、部品を配線して、読み取り API・文書の MCP・管理の MCP・セッションの開始を 1 つのアプリとして待ち受ける。 |
| [索引のサーバー / 配信元](./MOD-121.yaml) | 端末の設定の `sources[]` の行ごとに、配信元の設定の YAML をマージして検証し、配信する配信元の一覧を作る。 |
| [索引のサーバー / プロンプトの文書の変換](./MOD-356-38.yaml) | プロンプトの YAML を mdmark の Markdown と、サーバーが起動のときに使用する本文にするプロンプトの文書の変換の分類のファイルの並び。 |
| [索引のサーバー / 関連](./MOD-122.yaml) | `trace_related` の処理。起点の文書かコードのパスから、メタデータの `related` を深さと向きの指定でたどる。 |
| [索引のサーバー / 書き込み / hints.py](./MOD-123.py.yaml) | `write_docs` のスキーマの違反に、違反した項目のスキーマの説明を添える。 |
| [索引のサーバー / 配信元 / schema_ref.py](./MOD-124.py.yaml) | `documents[].schema` でほかの配信元のリビジョンのスキーマを指す参照の型と、その読み取り。 |
| [索引のサーバー / 配信元 / builtin.py](./MOD-172.py.yaml) | クローンのガイドを組み込みの配信元にする処理。 |
| [索引のサーバー / 読み取り API / service.py](./MOD-125.py.yaml) | 読み取り API の配信元の設定・文書の一覧・文書の取得・検討事項の取得。 |
| [索引のサーバー / 起動 / routes/read.py](./MOD-126.py.yaml) | 読み取り API のルーター（`/sources` の下）。 |
| [索引のサーバー / 読み取り API](./MOD-127.yaml) | dev-docs の画面のサーバーなどが呼ぶ読み取り API（配信元の一覧と状態・配信元の設定・文書の一覧と取得・検討事項・語での検索・リビジョンの一覧）。 |
| [索引のサーバー / アウトライン](./MOD-106-1.yaml) | アウトラインの分類（setup が仮のメタデータを付けるときのアウトラインと次の段階へ進むかの判定）。 |
| [索引のサーバー / 確認の時点](./MOD-106-2.yaml) | 確認の時点の分類（管理用の YAML の `checkpoint` の記録と、変わったファイルの一覧）。 |
| [索引のサーバー / アウトライン / types.py](./MOD-106-3.py.yaml) | アウトラインと次の段階へ進む理由の型。 |
| [索引のサーバー / アウトライン / markdown.py](./MOD-106-4.py.yaml) | Markdown のアウトラインの取り出し。 |
| [索引のサーバー / アウトライン / code.py](./MOD-106-5.py.yaml) | Python・TypeScript・JavaScript・package.json のアウトラインの取り出し。 |
| [索引のサーバー / アウトライン / service.py](./MOD-106-6.py.yaml) | アウトラインの対象の選択・読み取り・次の段階へ進む判定・1 行の JSON。 |
| [索引のサーバー / 確認の時点 / types.py](./MOD-106-7.py.yaml) | 確認の時点・起点・変わったファイルの一覧の型。 |
| [索引のサーバー / 確認の時点 / changed.py](./MOD-106-8.py.yaml) | 確認の時点の読み取りと、中身が変わったファイルの一覧。 |
| [索引のサーバー / 確認の時点 / record.py](./MOD-106-9.py.yaml) | 管理用の YAML への確認の時点の記録。 |
| [索引のサーバー / 本文のリンク](./MOD-113-1.yaml) | 本文のリンクの分類（setup が関連の候補を作るときの本文のリンクとパスの取り出し）。 |
| [索引のサーバー / 本文のリンク / types.py](./MOD-113-2.py.yaml) | 本文が指すファイルと取り出し方の型。 |
| [索引のサーバー / 本文のリンク / service.py](./MOD-113-3.py.yaml) | 本文のリンクとパスの取り出し・実在するファイルへの解決・1 行の JSON。 |
| [索引のサーバー / メタデータの偏り](./MOD-113-4.yaml) | メタデータの偏りの分類（ほぼ同じ description の組・1 件だけのタグ・半数以上に付くタグの洗い出し）。 |
| [索引のサーバー / メタデータの偏り / types.py](./MOD-113-5.py.yaml) | 数える行・偏り・結果と入力を読めない例外の型。 |
| [索引のサーバー / メタデータの偏り / service.py](./MOD-113-6.py.yaml) | 行の読み込み・類似度・偏りの洗い出し・JSON。 |
| [索引のサーバー / 書き込み / references.py](./MOD-130.py.yaml) | `rename` の改名後のパスの決定と、参照元の旧 ID・旧パスを指す箇所の書き換え。 |
| [索引のサーバー / 書き込み / replace.py](./MOD-131.py.yaml) | `replace_text` の文書の配下の文字列の値の置換。 |
| [索引のサーバー / 書き込みの後の通知 / types.py](./MOD-173.py.yaml) | `POST /_admin/post-write` の本文と応答の型と、通知の文面のプロンプトの ID・ルールの索引のファイル名。 |
| [索引のサーバー / 書き込みの後の通知 / notified.py](./MOD-174.py.yaml) | 会話キーごとに書き込みの後の通知をしたパスの記録。 |
| [索引のサーバー / 書き込みの後の通知 / service.py](./MOD-175.py.yaml) | 書き込んだパスの配信元・管理用の YAML の範囲と行の有無の判定と、通知の文面。 |
| [索引のサーバー / 起動 / routes/post_write.py](./MOD-176.py.yaml) | `POST /_admin/post-write` のルート。 |
| [プラグイン / ツール実行後のフック / post_tool_use.py](./MOD-177.py.yaml) | PostToolUse のフック。書き込んだパスを集めて `POST /_admin/post-write` に問い合わせ、返った文面を `additionalContext` で返す。 |
| [索引のサーバー / 書き込み / direct_commit.py](./MOD-178.py.yaml) | 直コミットの取得・コミット・プッシュ・照合・戻し。 |
| [索引のサーバー / 書き込み / commit_plan.py](./MOD-356-28.py.yaml) | 直コミットの書き込む先の決定と、書き込む前の変更の確認。 |
| [索引のサーバー / 書き込み / conflict.py](./MOD-238.py.yaml) | 書き込みの API が衝突したときの、編集を始めたときのコミットの確認・一時のワークツリーでのブランチへのコミット・衝突したときのスクリプトの実行。 |
| [索引のサーバー / 書き込み / secrets.py](./MOD-179.py.yaml) | 直コミットで書き込む値の秘密の値の照合。 |
| [索引のサーバー / 起動 / routes/write.py](./MOD-183.py.yaml) | 画面のサーバーが呼ぶ書き込みの API のルーター（`POST /sources/{source}/commits`）。 |
| [索引のサーバー / 書き込み / source_config.py](./MOD-239.py.yaml) | 書き込みの API が配信元の設定を直コミットで書き換えるときの許可・原本の取得・書き換えられないキー・検査。 |
| [索引のサーバー / 文書のストア / sqlite_rows.py](./MOD-237.py.yaml) | SQLite の表の行の読み取り専用の読み込みとキャッシュ、表と列の確認。 |
| [プラグイン / フックの端末の設定 / terminal_settings.py](./MOD-240.py.yaml) | フックが共通に使用する、接続先のポートと端末の設定のパスを決める規則と既定値。 |
| [索引のサーバー / 文書のMCP / docs_tools.py](./MOD-241.py.yaml) | 文書の MCP のツールの名前・注釈・要求のモデル・サービスの呼び出し・描画を 1 行に持つ表。 |
| [索引のサーバー / 文書のMCP / prompt_ids.py](./MOD-242.py.yaml) | 2 つの MCP が描画するプロンプトの ID を、2 つのツールの表から並べる。 |
| [索引のサーバー / 書き込み / operations.py](./MOD-243.py.yaml) | `write_docs` の操作の `op` ごとのモデルと、件数と `op` ごとの必須のキーの確認。 |
| [索引のサーバー / 書き込み / session.py](./MOD-244.py.yaml) | 1 回の書き込み・削除の作業状態と、ファイルの内容と文書の行き来。 |
| [索引のサーバー / 書き込み / document_check.py](./MOD-245.py.yaml) | 新しい内容を文書にして検査し、合格したら記録する処理。 |
| [索引のサーバー / 書き込み / owners.py](./MOD-246.py.yaml) | ファイルを持つ文書と、配信元の文書でないファイルの判定。 |
| [索引のサーバー / 書き込み / body.py](./MOD-247.py.yaml) | 操作の `@body` と `body_file` の列の確認と、作る文書の本文。 |
| [索引のサーバー / 書き込み / op_create.py](./MOD-248.py.yaml) | `create` の操作の適用。 |
| [索引のサーバー / 書き込み / op_update.py](./MOD-249.py.yaml) | `update`・`replace` の操作の適用。 |
| [索引のサーバー / 書き込み / rename_plan.py](./MOD-250.py.yaml) | `rename` の改名の前後の ID とパスと、改名した文書と参照元の本文の書き換え。 |
| [索引のサーバー / 書き込み / rename_referrers.py](./MOD-251.py.yaml) | `rename` で同じ配信元のほかの文書の参照を書き換える処理。 |
| [索引のサーバー / 書き込み / op_rename.py](./MOD-252.py.yaml) | `rename` の操作の適用。 |
| [索引のサーバー / 書き込み / op_replace_text.py](./MOD-253.py.yaml) | `replace_text` の操作の適用。 |
| [索引のサーバー / 書き込み / dispatch.py](./MOD-254.py.yaml) | 操作を種類ごとの適用へ振り分けて順に適用する処理と、書き込みの前後の確認。 |
| [索引のサーバー / 書き込み / delete_apply.py](./MOD-255.py.yaml) | 削除の対象の確認と参照の除外と、文書の削除の適用。 |
| [索引のサーバー / 書き込み / commit_target.py](./MOD-256.py.yaml) | 直コミットの配信元と計画・書く場所・排他・期限。 |
| [索引のサーバー / 書き込み / commit_checks.py](./MOD-257.py.yaml) | 直コミットの本文と秘密の値の検査と、書き込みの後の生成。 |
| [索引のサーバー / 書き込み / commit_run.py](./MOD-258.py.yaml) | `commit` を指定した `write_docs`・`delete_docs` を取り込みからプッシュまで進める処理。 |
| [索引のサーバー / 書き込み / commit_documents_apply.py](./MOD-259.py.yaml) | 書き込みの API の書き込みと削除の確認と適用。 |
| [索引のサーバー / 書き込み / commit_documents_run.py](./MOD-260.py.yaml) | 書き込みの API の 1 回の要求の、今のブランチと一時のワークツリーへの書き込み。 |
| [索引のサーバー / 書き込み / commit_documents.py](./MOD-261.py.yaml) | 書き込みの API の要求を 1 つの直コミットにする起点。 |
| [索引のサーバー / 起動 / serve_logging.py](./MOD-262.py.yaml) | `project-index serve` のログの出力先の設定と後片付け。 |
| [索引のサーバー / 起動 / reload.py](./MOD-263.py.yaml) | 配信元の一覧の再読み込みと、配信元の内容をキャッシュした部品のキャッシュの破棄・裏での検査。 |
| [索引のサーバー / 起動 / commands.py](./MOD-264.py.yaml) | `project-index` の `serve` 以外のサブコマンドの実行。 |
| [索引のサーバー / 検索 / excluded_kinds.py](./MOD-265.py.yaml) | `search_docs` の `filter` が除外した行の種類を指すときの通知。 |
| [索引のサーバー / 共通 / json_types.py](./MOD-266.py.yaml) | YAML・JSON から読み込んだ値の再帰の型エイリアス。 |
| [索引のサーバー / 配信元 / config_rows.py](./MOD-267.py.yaml) | 配信元の設定の `documents[]` の行とテーブルの行に閉じる検査と、`sqlite` を持つ行の列の説明のスキーマ。 |
| [索引のサーバー / 管理 / nav_operations.py](./MOD-268.py.yaml) | `write_nav` の操作 1 件の、`nav` の複製のタブと group への適用。 |
| [索引のサーバー / 検索 / hits.py](./MOD-269.py.yaml) | 条件に該当した文書と、その無作為の並び・この会話で返却済みの文書の除外。 |
| [索引のサーバー / 書き込み / array_elements.py](./MOD-270.py.yaml) | 列名が `[]`・`[{キー}]` を含む共通のキーへの操作の、オブジェクトの配列の要素への適用。 |
| [索引のサーバー / 起動 / deps.py](./MOD-271.py.yaml) | ルートが配線済みの関数を受け取る依存の注入。 |
| [索引のサーバー / 起動 / openapi.py](./MOD-272.py.yaml) | 読み取り API・端末の設定の API・書き込みの API の OpenAPI の作成と、配置する `schemas/openapi.json` の生成。 |
| [索引のサーバー / 共通 / source_access.py](./MOD-350-1.py.yaml) | 作業場所から使える配信元と権限の型。 |
| [索引のサーバー / 配信元 / scripts.py](./MOD-352-2.py.yaml) | 配信元のスクリプトの `config_commit` のリビジョンからの実行と、スクリプトのフォルダの状態のハッシュ。 |
| [索引のサーバー / 配信元 / source_at.py](./MOD-352-4.py.yaml) | 配信中の配信元の設定の、作業ツリー・ワークツリーからの再読み込みとそのキャッシュ。 |
| [索引のサーバー / 検索 / exclusion.py](./MOD-352-5.py.yaml) | 文書の行の `search_exclude` の、行のスキーマから作った項目での検査。 |
| [索引のサーバー / 管理 / write_nav.py](./MOD-352-6.py.yaml) | 管理の MCP の `write_nav` の中身。 |
| [索引のサーバー / 配信元 / registry_status.py](./MOD-352-7.py.yaml) | 配信元の一覧が ID の重なる行を除外するときの状態の差し替え。 |
| [索引のサーバー / 管理](./MOD-352-8.yaml) | 管理の MCP のツールの中身と応答の文を受け持つ管理の分類のファイルの並びと、ツールごとのファイルへの分け方。 |
| [索引のサーバー / 文書のストア / common_keys.py](./MOD-354-1.py.yaml) | 共通のキーの値が宣言した型に合うかの判定と、型に合わない共通のキーの同期のずれの行。 |
<!-- /table -->
