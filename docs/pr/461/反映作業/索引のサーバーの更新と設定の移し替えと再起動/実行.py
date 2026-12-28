"""クローンを更新し、端末の設定を version 2 へ移し替えて変更前の待ちの値を記載してから、索引のサーバーを再起動する。

update は移し替えが要ると再起動せずに戻るため、端末の設定を書き換えた後に restart を呼ぶ。
"""

import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import shared  # noqa: E402

dry_run = shared.parse_dry_run()
# 前提確認
try:
    status = shared.retry(shared.status)
    head = shared.retry(shared.clone_head)
    remote = shared.retry(shared.remote_head)
    before = shared.SETTINGS.read_text(encoding="utf-8")
    version = shared.settings_version(before)
    if version not in ("1", "2"):
        msg = f"端末の設定の version が 1 でも 2 でもない: {version}"
        raise RuntimeError(msg)
    after = shared.add_old_waits(shared.migrated(before))
    shared.validate(after)
except Exception as error:  # noqa: BLE001
    print("前提確認: failed")
    print(f"status / rev-parse HEAD / ls-remote origin develop / {shared.SETTINGS}: {error}")
    sys.exit(1)
running = status["commit"]
if running != remote and status["loading"]:
    print("前提確認: failed")
    print("配信元の読み込みが終わっていない（loading: true）。終わった後に再度実行する")
    sys.exit(1)
print("前提確認: ok")

# 計画（--dry-run もここを通る）
print(f"稼働中のプロセス: pid {status['pid']}・起動した commit {running}")
print(f"クローンの HEAD: {head}")
print(f"リモートの develop: {remote}")
if not shared.check_arguments(("update", "restart"), tolerated=dry_run and running != remote):
    sys.exit(1)
updated = running == remote
print(f"稼働中のプロセスが更新前か: ok（{'更新済み' if updated else '更新前'}）")
print("移し替えた端末の設定の検証: ok")
if updated and after == before:
    print("端末の設定の移し替え: skipped")
    print("索引のサーバーの更新と再起動: skipped")
    sys.exit(0)
shared.show_diff(before, after)
if dry_run:
    print(f"端末の設定の移し替え: {'skipped' if after == before else 'changed'}")
    print("索引のサーバーの更新と再起動: changed")
    sys.exit(0)

# 適用
try:
    shared.record_before(status)
    # 取り込みを先に行い、端末の設定だけが新しい状態を短くする
    outcome = {} if updated else shared.call_once("update")
    if after == before:
        print("端末の設定の移し替え: skipped")
    else:
        backup = shared.replace_settings(before, after)
        print(f"端末の設定の移し替え: changed（バックアップ {backup}）")
    if not outcome.get("restarting"):
        shared.call_once("restart")
except Exception as error:  # noqa: BLE001
    print("索引のサーバーの更新と再起動: failed")
    print(error)
    sys.exit(1)
print("索引のサーバーの更新と再起動: changed")
