#!/usr/bin/env python3
"""Reproduce an unlinked Nginx log with disposable files and a loopback-only listener.
Run as a regular Linux user. See README.md for dependencies and assumptions.
"""
import argparse
import os
from pathlib import Path
import socket
import shutil
import signal
import subprocess as sp
import sys
from tempfile import TemporaryDirectory
import time

SEED = b"/seed-00000 200\n" * (2**20 - 1)
BEFORE = b"/start-0001 200\n"
DURING = b"/during 200\n"
AFTER = b"/after 200\n"


def run(*args):
    return sp.check_output(args, text=True, timeout=8).strip()


def require(test, message):
    if not test:
        raise RuntimeError(message)


def wait_for(predicate, message):
    for _ in range(250):
        result = predicate()
        if result:
            return result
        time.sleep(0.02)
    raise RuntimeError(message)


def identity(st):
    return st.st_dev, st.st_ino


def handles(pids, key):
    found = []
    for pid in pids:
        for f in Path(f"/proc/{pid}/fd").iterdir():
            try:
                s = f.stat()
            except FileNotFoundError:
                continue
            if identity(s) == key:
                found.append((pid, f, s))
    return found


def used(path):
    return int(run("df", "-B1", "--output=used", path).splitlines()[-1])


def lab(base, mode, nginx):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    for name in ("data", "logs", "html"):
        (base / name).mkdir()
    for name in ("start-0001", "during", "after"):
        (base / "html" / name).write_text("OK\n")
    log = base / "data" / "access.log"
    old = log.with_suffix(".log.1")
    with log.open("xb") as seed:
        seed.write(SEED)
        seed.flush()
        os.fsync(seed.fileno())

    (base / "nginx.conf").write_text(f"""
daemon off;
worker_processes 2;
pid lab.pid;
error_log logs/error.log notice;
events {{ worker_connections 64; }}
http {{
    client_body_temp_path client_body;
    proxy_temp_path proxy;
    fastcgi_temp_path fastcgi;
    uwsgi_temp_path uwsgi;
    scgi_temp_path scgi;
    log_format proof '$uri $status';
    access_log data/access.log proof;
    server {{
        listen 127.0.0.1:{port};
        root html;
    }}
}}
""")
    cmd = [nginx, "-e", "stderr", "-p", str(base) + "/", "-c", "nginx.conf"]
    p = sp.Popen(cmd, cwd=base)
    reader = None
    try:
        def ready():
            require(p.poll() is None, "Nginx exited. Check the build and path.")
            ids = [pid for pid, parent in (r.split() for r in run("ps", "-e", "-o", "pid=,ppid=").splitlines())
                   if parent == str(p.pid)]
            return (base / "lab.pid").exists() and len(ids) == 2 and list(map(int, ids))

        workers = wait_for(ready, "Expected two workers")
        ids = [p.pid, *workers]
        require((base / "lab.pid").read_text().strip() == str(p.pid), "Unexpected master PID")

        def get(path):
            code = run("curl", "-q", "--noproxy", "*",
                       "--max-time", "4", "-sS", "-o", "/dev/null", "-w",
                       "%{http_code}", f"http://127.0.0.1:{port}/" + path)
            require(code == "200", "Unexpected HTTP status: " + code)

        get("start-0001")
        wait_for(lambda: log.stat().st_size == 2**24, "Initial size was not 16 MiB")
        with log.open("rb") as f:
            f.seek(-len(BEFORE), 2)
            require(f.read() == BEFORE, "First record was not found")
            os.fsync(f.fileno())
        key = identity(log.stat())
        wait_for(lambda: len(handles(ids, key)) == 3, "Expected three Nginx references")
        who = ids.copy()
        first = used(log.parent)
        print(f"\n{mode} | old inode {key[1]} | bytes")
        print("stage          path_bytes old_bytes old_alloc old_ngx reader du_dir df_used_delta")

        def measure(stage):
            refs = handles(who, key)
            s = refs[0][2] if refs else None
            named = log.stat().st_size if log.exists() else "-"
            du = run("du", "-s", "-B1", log.parent).split()[0]
            print(stage.ljust(14), named, s.st_size if s else "-",
                  s.st_blocks * 512 if s else "-", sum(r[0] in ids for r in refs),
                  sum(r[0] not in ids for r in refs), du, used(log.parent) - first)

        def check_lsof(expected):
            lines = run("lsof", "-nP", "-a", "-p", ",".join(map(str, who)), "+L1")
            rows = [line for line in lines.splitlines() if str(log) in line and "(deleted)" in line]
            require(len(rows) == expected, "Unexpected lsof rows: " + str(rows))
            print("Matching lsof rows", len(rows))
            if mode in ("unlink", "reader"):
                for line in [lines.splitlines()[0], *rows]:
                    print(line.replace(str(base), "LAB"))

        measure("initial")
        if mode == "reader":
            reader = sp.Popen(["tail", "-n", "0", "-f", str(log)], stdout=sp.DEVNULL)
            wait_for(lambda: handles([reader.pid], key), "tail did not open the log")
            who.append(reader.pid)
        if mode == "rotate":
            log.rename(old)
        else:
            log.unlink()
        if mode == "replace":
            log.touch(exist_ok=False)
        measure("name-changed")
        get("during")
        def grew():
            refs = handles(ids, key)
            return refs and refs[0][2].st_size == 2**24 + len(DURING) and refs[0][1]
        fd = wait_for(grew, "No growth on original inode")
        with fd.open("rb") as f:
            f.seek(-len(DURING), 2)
            require(f.read() == DURING, "Expected record missing on old inode")
            os.fsync(f.fileno())
        if mode == "replace":
            require(log.stat().st_size == 0, "Replacement was written early")
        if mode != "rotate":
            check_lsof(4 if reader else 3)
        measure("during")
        if mode == "unlink":
            print("Old file via one descriptor:", run(
                "stat", "-Lc", "device=%Hd:%Ld inode=%i links=%h size=%s blocks=%b unit=%B", fd))
        require(p.poll() is None and (base / "lab.pid").read_text().strip() == str(p.pid),
                "Master PID changed")
        sp.run([*cmd, "-s", "reopen"], cwd=base, check=True, timeout=8)
        wait_for(lambda: log.exists() and identity(log.stat()) != key
                 and not handles(ids, key) and len(handles(ids, identity(log.stat()))) == 3,
                 "Workers did not switch logs")
        get("after")
        wait_for(lambda: log.read_bytes() == AFTER, "New log did not receive /after")
        with log.open("rb") as f:
            os.fsync(f.fileno())
        measure("after-reopen")
        require(p.poll() is None and all(handles([i], identity(log.stat())) for i in ids),
                "Original processes no longer hold the new log")
        if reader:
            check_lsof(1)
            reader.terminate()
            reader.wait(timeout=4)
            who.remove(reader.pid)
            measure("reader-closed")
        if mode == "rotate":
            require(identity(old.stat()) == key and old.stat().st_nlink == 1,
                    "Rotated file missing")
            print("Linked archive bytes", old.stat().st_size)
        print("New log:", log.read_text().strip())
    finally:
        if reader and reader.poll() is None:
            reader.terminate()
            reader.wait(timeout=4)
        if p.poll() is None:
            p.send_signal(signal.SIGQUIT)
            try:
                p.wait(timeout=6)
            except sp.TimeoutExpired:
                p.terminate()
                p.wait(timeout=6)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=["unlink", "reader", "replace", "rotate", "all"],
                        nargs="?", default="all")
    opt = parser.parse_args()
    require(sys.platform == "linux" and os.geteuid() != 0, "Use a non-root Linux account")
    os.environ.pop("NGINX", None)
    os.environ["LC_ALL"] = "C"
    cwd = Path.cwd()
    require(shutil.disk_usage(cwd).free > 100 * 2**20, "Keep at least 100 MiB free")
    for tool in ("curl", "df", "du", "lsof", "ps", "tail", "stat"):
        require(shutil.which(tool), f"Missing program: {tool}")
    nginx = shutil.which(os.getenv("NGINX_BIN", "nginx"))
    require(nginx, "Set NGINX_BIN to the path of an Nginx binary")
    nginx = str(Path(nginx).resolve())
    sp.run([nginx, "-v"], check=True)
    cases = ["unlink", "reader", "replace", "rotate"] if opt.case == "all" else [opt.case]
    for mode in cases:
        with TemporaryDirectory(dir=cwd, prefix="ngx-") as d:
            lab(Path(d), mode, nginx)


if __name__ == "__main__":
    main()
