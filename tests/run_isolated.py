"""Run offline tests in a disposable checkout before importing any application code.

Use python -B -I -S tests/run_isolated.py [--check] [-p test_web_server.py].
The guards catch accidental access from these trusted tests, not hostile code.
"""
import argparse
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
import weakref
from urllib.parse import urlsplit
from urllib.request import url2pathname


ROOT = Path(__file__).resolve().parents[1]
EXTENSION = Path("browser/yingdao-plan-read")
NODE_FIXTURES = ("browser_reader.cjs", "browser_patrol.cjs")


def copy_sources(target):
    # Never copy an entire directory: it may contain a local key, cache or a live database.
    files = [Path("tests/run_isolated.py"), Path("scripts/recover_plan_review.py"),
             Path("config/ai_analysis.schema.json"),
             Path("config/timeout_suggestion.schema.json")]
    files.extend(Path("tests") / name for name in NODE_FIXTURES)
    files.extend(EXTENSION / name for name in (
        "background.js", "manager.js", "manifest.json", "popup.html", "popup.js", "reader.js"))
    for folder, pattern in (("app", "*.py"), ("src/rpa_monitor", "*.py"), ("tests", "test_*.py")):
        files.extend(path.relative_to(ROOT) for path in (ROOT / folder).glob(pattern))
    for relative in files:
        source = ROOT / relative
        if source.is_symlink() or source.resolve(strict=True) != source or not source.is_file():
            raise RuntimeError(f"Refusing a linked or invalid source: {relative}")
        (target / relative).parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(source, target / relative)
    # The lock and Windows lifecycle tests spawn Python via -c. Protect those children too.
    (target / "sitecustomize.py").write_text(
        "import os\ntry:\n    from run_isolated import guard\n    guard()\n"
        "except BaseException:\n    os._exit(91)\n", encoding="utf-8")


def environment(root):
    keep = {"SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "COMSPEC", "SYSTEMDRIVE",
            "PROCESSOR_ARCHITECTURE", "PROGRAMFILES", "PROGRAMFILES(X86)"}
    env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    for key, folder in (("USERPROFILE", "home"), ("HOME", "home"), ("APPDATA", "roaming"),
                        ("LOCALAPPDATA", "local"), ("CODEX_HOME", "codex"),
                        ("TEMP", "tmp"), ("TMP", "tmp"), ("TMPDIR", "tmp")):
        (root / folder).mkdir(exist_ok=True)
        env[key] = str(root / folder)
    env.update(PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1",
               PYTHONPATH=os.pathsep.join(str(root / p) for p in (".", "src", "tests")),
               NO_PROXY="127.0.0.1,localhost")
    return env


def guard():
    if ROOT.name != "checkout" or not ROOT.parent.name.startswith("sentinel-tests-") or (
            Path(os.environ["HOME"]).resolve() != ROOT / "home"):
        raise RuntimeError("Refusing to run in the original checkout")
    sys.path[:0] = [str(ROOT), str(ROOT / "src")]
    listeners = weakref.WeakValueDictionary()
    original_bind = socket.socket.bind

    def bind(sock, address):
        if address != ("127.0.0.1", 0):
            raise PermissionError("Only ephemeral IPv4 loopback test servers are allowed")
        original_bind(sock, address)
        listeners[sock.getsockname()] = sock

    socket.socket.bind = bind
    commands = [[sys.executable, *args, "-c"] for args in ((), ("-X", "utf8"), ("-B", "-X", "utf8"))]
    node = shutil.which("node")
    if node:
        commands.extend([node, str(ROOT / "tests" / name)] for name in NODE_FIXTURES)

    def allowed(command):
        if isinstance(command, str):  # Windows has already flattened argv.
            return any(command.startswith(subprocess.list2cmdline(cmd) + " ") if cmd[-1] == "-c"
                       else command == subprocess.list2cmdline(cmd) for cmd in commands)
        return any(list(command[:len(cmd)]) == cmd for cmd in commands)

    def inside(path):
        if isinstance(path, int) or path in (os.devnull, ":memory:"):
            return
        name = os.fsdecode(path)
        if name.startswith("file:"):
            uri = urlsplit(name)
            if uri.netloc:
                raise PermissionError("Remote file disabled")
            name = url2pathname(uri.path)
        if not Path(name).resolve().is_relative_to(ROOT):
            raise PermissionError("Test file access outside disposable checkout")

    def audit(event, args):
        if event == "open" and not isinstance(args[0], int):
            path, mode, flags = args
            if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
                inside(path)
            else:
                file = Path(os.fsdecode(path))
                if file.name in (".env", "desktop.pub", "models_cache.json") or "data" in file.parts:
                    inside(path)
        elif event in ("os.mkdir", "os.remove", "os.rmdir", "os.chdir", "os.chmod", "sqlite3.connect"):
            inside(args[0])
        elif event == "os.rename":
            inside(args[0])
            inside(args[1])
        elif event == "socket.connect":
            server = listeners.get(args[1])
            if server is None or server.fileno() < 0:
                raise PermissionError("Not a test server")
        elif event == "socket.getaddrinfo" and args[0] not in ("127.0.0.1", "localhost"):
            raise PermissionError("External name resolution disabled")
        elif event == "subprocess.Popen":
            if args[2]:
                inside(args[2])
            if not allowed(args[1]):
                raise PermissionError("Only test helper processes are allowed")
        elif event in ("os.system", "os.startfile", "os.symlink", "os.link", "socket.sendto"):
            raise PermissionError("External or linked test action disabled")
        elif event == "ctypes.dlsym" and str(args[1]).startswith(("CredRead", "CredWrite", "NCryptOpen")):
            raise PermissionError("Windows credentials disabled in tests")

    sys.addaudithook(audit)
    return audit


def run(pattern, check):
    audit = guard()
    if Path.cwd().resolve() != ROOT or Path(tempfile.gettempdir()).resolve() != ROOT / "tmp":
        raise RuntimeError("Test directories did not resolve inside the temporary checkout")
    if any((ROOT / p).exists() for p in ("data", ".env", EXTENSION / "desktop.pub", "web/dist")):
        raise RuntimeError("Unsafe or stale test fixture")
    if check:
        # Exercise guard rules without touching any outside path or opening a network connection.
        for event, args in (("open", (str(ROOT.parent / "outside"), "w", os.O_WRONLY)),
                            ("sqlite3.connect", ((ROOT.parent / "outside").as_uri() + "?mode=ro",)),
                            ("socket.connect", (None, ("127.0.0.1", 1))),
                            ("subprocess.Popen", (None, ["external"], None, None))):
            try:
                audit(event, args)
            except PermissionError:
                continue
            raise RuntimeError("Isolation check failed: " + event)
        from rpa_monitor import config, storage, timeout_cache
        if any(module.DATA_DIR != ROOT / "data" for module in (config, storage, timeout_cache)):
            raise RuntimeError("Wrong module data path")
        subprocess.run([sys.executable, "-c",
                        "import sys; from pathlib import Path; assert 'sitecustomize' in sys.modules; "
                        "from rpa_monitor import config; assert config.DATA_DIR == Path.cwd() / 'data'"],
                       check=True, timeout=15)
        print("Isolated checkout, child Python, paths, network and process checks passed.")
        return 0
    suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"), pattern=pattern)
    if not suite.countTestCases():
        raise RuntimeError("No matching tests")
    return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="verify isolation without running tests")
    parser.add_argument("-p", "--pattern", default="test_*.py")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="sentinel-tests-") as directory:
        root = Path(directory).resolve() / "checkout"
        copy_sources(root)
        entry = ("import sys; sys.path.insert(0, 'tests'); from run_isolated import run; "
                 "sys.exit(run(sys.argv[1], sys.argv[2]=='1'))")
        return subprocess.run([sys.executable, "-I", "-B", "-S", "-X", "utf8", "-c",
                               entry, args.pattern, str(int(args.check))],
                              cwd=root, env=environment(root)).returncode


if __name__ == "__main__":
    sys.exit(main())
