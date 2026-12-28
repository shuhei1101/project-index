"""検証用のプラグインを作る。使い方: python make_plugin.py {フォルダ} {ポート} {timeout か none} {alwaysLoad: true / false}"""

import json
import sys
from pathlib import Path

folder, port, timeout, always = Path(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]
(folder / ".claude-plugin").mkdir(parents=True, exist_ok=True)
manifest = {"name": "poc461", "version": "0.0.1", "description": "timeout の検証"}
(folder / ".claude-plugin/plugin.json").write_text(json.dumps(manifest, ensure_ascii=False))
row: dict[str, object] = {"type": "http", "url": f"http://127.0.0.1:{port}/mcp/"}
if timeout != "none":
    row["timeout"] = int(timeout)
if always == "true":
    row["alwaysLoad"] = True
(folder / ".mcp.json").write_text(json.dumps({"mcpServers": {"waiter": row}}, indent=2))
