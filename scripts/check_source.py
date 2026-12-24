"""Check Sentinel publication boundaries without printing matched secret material."""
from pathlib import Path, PurePosixPath
import argparse
import re
import subprocess
import sys

BLOCKED = {".env", "desktop.pub", "monitor_config.json", "monitor_state.json", "monitor_status.json", "roster_cache.json", "run_records.json",
           "data", "screenshots", "回收站", "node_modules", "dist", ".venv", "__pycache__"}
SUFFIXES = {".db", ".sqlite", ".sqlite3", ".ndjson", ".log", ".pem", ".key", ".pfx", ".pyc",
            ".png", ".jpg", ".jpeg", ".webp", ".zip", ".bundle", ".bak"}
SECRETS = {
    "private key": r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----",
    "access token": r"(?:github_pat_|gh[pousr]_|sk-(?:proj-)?|AKIA|xox[baprs]-)[A-Za-z0-9_=-]{16,}",
    "credentials in URL": r"(?i)\b(?:https?|postgres(?:ql)?|mysql)://[^\s/:]+:[^@\s]+@",
    "bearer": r"(?i)\bbearer\s+[a-z0-9_.=-]{24,}",
    "credential assignment": r"""(?ix)(?:access_key_(?:id|secret)|api[_-]?key|password|secret|token)
        ['"]?[ \t]*[:=][ \t]*['"]?(?!YINGDAO_ACCESS_KEY_SECRET\b)[A-Z0-9+_.=/-]{24,}""",
    "private path": r"(?i)[a-z]:[/\\]+users[/\\]+(?!public\b|default\b|your_name\b)[\w.-]+[/\\]",
}


def problems(name, raw):
    path = PurePosixPath(name.lower())
    if (BLOCKED.intersection(path.parts) or path.suffix in SUFFIXES
            or (path.name.startswith(".env.") and name != ".env.example")):
        return ["local file"]
    try:
        text = raw.decode("utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")
    except UnicodeError:
        return ["unknown encoding"]
    if "\x00" in text:
        return ["binary file"]
    if path.suffix == ".vbs" and not raw.startswith(b"\xff\xfe"):
        return ["launcher encoding"]
    return [label for label, pattern in SECRETS.items() if re.search(pattern, text)]


def self_test():
    for path, sample in (("data/state.json", b"{}"), (".env", b""),
                         ("browser/desktop.pub", b"x"), ("web/dist/index.html", b"-"),
                         ("x.py", b"ghp_" + b"X" * 30),
                         ("y.py", b"key = 'a'\napi_key = '" + b"A" * 32 + b"'"),
                         ("doc.md", b"-----BEGIN " + b"PRIVATE KEY-----")):
        if not problems(path, sample):
            raise RuntimeError("guard failed on synthetic sample")
    if problems(".env.example", b"KEY=\n") or problems("test.py", b"pass"):
        raise RuntimeError("guard rejected a safe fixture")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--since", help="also check intermediate commits after this base revision")
    args = parser.parse_args()
    if args.self_test:
        self_test()
    # Scan indexed bytes, never local configuration, generated builds or ignored data.
    entries = subprocess.check_output(["git", "ls-files", "--stage", "-z"]).split(b"\0")
    if args.since:
        base = subprocess.check_output(
            ["git", "rev-parse", "--verify", "--end-of-options", args.since + "^{commit}"]
        ).decode("ascii").strip()
        subprocess.run(["git", "merge-base", "--is-ancestor", base, "HEAD"], check=True)
        for rev in subprocess.check_output(["git", "rev-list", base + "..HEAD"]).splitlines():
            tree = subprocess.check_output(["git", "ls-tree", "-rz", rev.decode("ascii")])
            for item in filter(None, tree.split(b"\0")):
                meta, path = item.split(b"\t", 1)
                mode, _kind, oid = meta.split()
                entries.append(mode + b" " + oid + b" 0\t" + path)
    unique = set(filter(None, entries))
    failures = []
    for entry in sorted(unique):
        meta, name = entry.split(b"\t", 1)
        mode, oid, stage = meta.split()
        path = name.decode("utf8")
        if mode not in (b"100644", b"100755") or stage != b"0":
            failures.append((path, "unexpected mode or conflict"))
            continue
        raw = subprocess.check_output(["git", "cat-file", "blob", oid.decode("ascii")])
        failures.extend((path, label) for label in problems(path, raw))
    for path, issue in failures:
        print(f"{ascii(path)}: {issue}")
    print(f"Checked {len(unique)} file versions, {len(failures)} findings.")
    return int(bool(failures) or not unique)


if __name__ == "__main__":
    sys.exit(main())
