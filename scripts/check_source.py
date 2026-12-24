"""Check Sentinel publication boundaries without printing matched secret material."""
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys

BLOCKED = {".env", "desktop.pub", "monitor_config.json", "monitor_state.json", "run_records.json",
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
    if "--self-test" in sys.argv:
        self_test()
    # Scan indexed bytes, never local configuration, generated builds or ignored data.
    entries = subprocess.check_output(["git", "ls-files", "--stage", "-z"]).split(b"\0")
    failures = []
    for entry in filter(None, entries):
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
    print(f"Checked {len(entries)-1} indexed files, {len(failures)} findings.")
    return int(bool(failures) or len(entries) < 2)


if __name__ == "__main__":
    sys.exit(main())
