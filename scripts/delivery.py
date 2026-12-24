"""Read-only version checks, source recovery rehearsal and GitHub delivery metrics."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
from pathlib import Path
import re
from statistics import median
import subprocess
import tempfile
from datetime import datetime
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
REPO = "GuangWenHub/rpa-sentinel"
VERSION = re.compile(r"v(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)")


def run(*args):
    return subprocess.check_output(args, cwd=ROOT, stderr=subprocess.PIPE)


def git(*args):
    return run("git", *args).decode("utf8").strip()


def is_checkout():
    return (ROOT / ".git").exists() and Path(git("rev-parse", "--show-toplevel")).resolve() == ROOT


def inspect():
    if not is_checkout():
        return {"build": "源码包 · 未核实提交"}
    commit = git("rev-parse", "--verify", "HEAD")
    tags = [tag for tag in git("tag", "--points-at", commit).splitlines() if VERSION.fullmatch(tag)]
    changes = git("status", "--porcelain", "-uall").splitlines()
    version = tags[0] if len(tags) == 1 and not changes else "开发版"
    return {"build": f"{version} · {commit[:12]}" + (" · 有本地改动" if changes else ""),
            "commit": commit, "tree": git("rev-parse", "HEAD^{tree}"), "changes": len(changes)}


def rehearse(ref):
    if not is_checkout():
        raise ValueError("expected a Git checkout of this project")
    # Only unpack regular source files. Never start the restored program or touch current data.
    commit = git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}")
    expected = {}
    for item in run("git", "ls-tree", "-rz", commit).split(b"\0"):
        if not item:
            continue
        header, name = item.split(b"\t", 1)
        mode, kind, oid = header.split()
        if kind != b"blob" or mode not in (b"100644", b"100755"):
            raise ValueError("unsupported tree entry")
        expected[name.decode("utf8")] = oid.decode("ascii")
    data = run("git", "-c", "core.autocrlf=false", "archive", "--format=zip", commit)
    with tempfile.TemporaryDirectory(prefix="sentinel-rehearse-") as tmp, ZipFile(io.BytesIO(data)) as archive:
        root = Path(tmp).resolve()
        actual = {}
        for entry in archive.infolist():
            if entry.is_dir():
                continue
            name = entry.filename
            path = (root / name).resolve()
            if (name not in expected or name in actual or not path.is_relative_to(root)
                    or ":" in name or "\\" in name or ".." in name.split("/")):
                raise ValueError("unsafe archive entry")
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as stream:
                stream.write(archive.read(entry))
            content = path.read_bytes()
            blob = b"blob %d\0" % len(content) + content
            actual[name] = hashlib.new("sha1" if len(expected[name]) == 40 else "sha256", blob).hexdigest()
        if actual != expected or not actual:
            raise ValueError("restored tree mismatch")
    return {"commit": commit, "verifiedFiles": len(actual), "archiveSha256": hashlib.sha256(data).hexdigest()}


def metrics():
    # Closed PRs are paged, including those merged into intermediate branches.
    result = run("gh", "api", "--paginate", f"repos/{REPO}/pulls?state=closed&per_page=100",
                 "--jq", "map([.created_at,.merged_at,.base.ref])")
    rows = [row for page in map(json.loads, result.splitlines()) for row in page if row[1]]
    hours = [(datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds() / 3600
             for a, b, _ in rows]
    issues = run("gh", "api", f"repos/{REPO}/issues?state=open&per_page=100",
                 "--paginate", "--jq", "map(if .pull_request then 1 else 0 end)")
    opened = [x for page in map(json.loads, issues.splitlines()) for x in page]
    return {"mergedPRs": len(rows), "mergedIntoMain": sum(dest == "main" for _, _, dest in rows),
            "medianMergeHours": round(median(hours), 2) if hours else None,
            "openPRs": sum(opened), "openIssues": len(opened) - sum(opened)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["inspect", "rehearse", "metrics"])
    parser.add_argument("ref", nargs="?", default="HEAD")
    args = parser.parse_args()
    try:
        result = {"inspect": inspect, "rehearse": lambda: rehearse(args.ref), "metrics": metrics}[args.command]()
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"无法完成核验。请核对仓库、提交和工具授权（{type(exc).__name__}）。") from None
    print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()
