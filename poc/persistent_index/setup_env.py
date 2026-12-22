"""計測用に、配信元のリポジトリ・Git の管理外の配信元・端末の設定を /tmp/poc-413/ へ複製する。"""
import os, re, shutil, subprocess, sys, time
from pathlib import Path
import yaml

HOME = Path.home()
OUT = Path("/tmp/poc-413")
MNT = Path("/mnt/c/Users/shuhe/repo/tmp/poc-413")
WORKSPACES = HOME / ".local/share/aituber/workspaces"
PLUGIN = HOME / ".claude/plugins/cache/mindstella"

def run(*args, cwd=None, check=True):
    done = subprocess.run([str(a) for a in args], cwd=cwd, capture_output=True, text=True)
    if check and done.returncode:
        sys.exit(f"{args} -> {done.returncode}\n{done.stderr[-2000:]}")
    return done.stdout.strip()

def rsync(src, dst, *extra):
    dst.mkdir(parents=True, exist_ok=True)
    run("rsync", "-a", *extra, f"{src}/", f"{dst}/")

def copy_repo(name):
    src, dst = HOME / "repo" / name, OUT / "repo" / name
    # .git の worktrees/（実際のワークツリーを指す）・フックは複製しない
    rsync(src / ".git", dst / ".git", "--exclude=/worktrees", "--exclude=/hooks", "--exclude=*.lock")
    run("git", "config", "--unset", "core.worktree", cwd=dst, check=False)
    run("git", "read-tree", "HEAD", cwd=dst)
    run("git", "checkout-index", "-a", "-f", "-q", cwd=dst)
    bare = OUT / "remotes" / f"{name}.git"
    bare.parent.mkdir(parents=True, exist_ok=True)
    run("git", "clone", "--bare", "-q", dst, bare)
    run("git", "remote", "set-url", "origin", bare, cwd=dst)
    run("git", "config", "--unset-all", "remote.origin.pushurl", cwd=dst, check=False)
    add_worktree(name, "develop")
    # 実際のワークツリーの内容（未 commit の変更・Git が無視するファイルを含む）を重ねる
    wsrc, wdst = src / ".claude/worktrees/develop", dst / ".claude/worktrees/develop"
    rsync(wsrc, wdst, "--delete", "--exclude=/.git", "--exclude=.venv", "--exclude=node_modules",
          "--exclude=__pycache__", "--exclude=/.claude/worktrees")
    for link in (".venv", "node_modules"):
        if (wsrc / link).exists() and not (wdst / link).exists():
            (wdst / link).symlink_to(wsrc / link)
    run("git", "update-index", "-q", "--refresh", cwd=wdst, check=False)

def add_worktree(name, ref, folder=None):
    dst = OUT / "repo" / name
    path = dst / ".claude/worktrees" / (folder or ref.replace("/", "-"))
    run("git", "worktree", "add", "-f", "-q", *(["--detach"] if folder else []), path, ref, cwd=dst)
    return path

def rewrite(text):
    return (str(text).replace("/mnt/c/Users/shuhe/repo/tmp/nandemo-kaiwa", f"{MNT}/nandemo-kaiwa")
            .replace(str(WORKSPACES), f"{OUT}/workspaces").replace(str(PLUGIN), f"{OUT}/plugin/mindstella")
            .replace(f"{HOME}/repo", f"{OUT}/repo"))

def main():
    if OUT.exists():
        sys.exit(f"{OUT} が既にあります")
    settings = yaml.safe_load((HOME / ".config/project-index/settings.yaml").read_text())
    names, sources = set(), []
    for row in settings["sources"]:
        config = Path(row["config"][0])
        if matched := re.match(rf"{HOME}/repo/([^/]+)/\.claude/worktrees/develop/", str(config)):
            names.add(matched[1])
        elif config.exists():
            rsync(config.parent, Path(rewrite(config.parent)))
        else:
            print("設定のファイルが無い:", config); continue
        sources.append({"id": row["id"], "config": [rewrite(c) for c in row["config"]],
                        "scope": {"write": ["/**"]}, **({"storage": row["storage"]} if "storage" in row else {})})
    for name in sorted(names):
        started = time.time(); copy_repo(name); print(name, f"{time.time()-started:.0f}s", flush=True)
    settings["sources"] = sources
    settings["clone"] = str(OUT / "repo/project-index/.claude/worktrees/develop")
    settings.pop("mindstella", None)
    (OUT / "settings.yaml").write_text(yaml.safe_dump(settings, allow_unicode=True, sort_keys=False))
    # 全てのワークツリーが複製先の .git を指すことを確認する
    for name in sorted(names):
        for line in run("git", "worktree", "list", "--porcelain", cwd=OUT / "repo" / name).splitlines():
            if line.startswith("worktree "):
                common = run("git", "rev-parse", "--path-format=absolute", "--git-common-dir", cwd=line[9:])
                assert common == str(OUT / "repo" / name / ".git"), (line, common)
    print("確認: 全てのワークツリーの git-common-dir が複製先")

if __name__ == "__main__":
    main()
