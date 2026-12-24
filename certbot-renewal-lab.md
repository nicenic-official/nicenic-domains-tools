# Two runs of `certbot renew`, one replaced certificate

Run a small ACME lab on Linux to answer two questions independently. Which managed certificate changed during a renewal check? When did a fresh TLS client start receiving it?

The first run skips two certificates. The second renews just one, while an in-memory TLS service continues to present its previous leaf. The lab then reloads the certificate in that service and tests what the deploy hook sees during two kinds of dry run.

## What runs locally

[Let's Encrypt Pebble](https://github.com/letsencrypt/pebble) acts as a private ACME test server. A loopback DNS responder directs three reserved names to `127.0.0.1`. Pebble validates HTTP-01 challenges served by Certbot's standalone plugin. A Python TLS context loads the shop certificate and serves one fresh connection per observation.

| Managed name | Names on the certificate | Lab lifetime |
| --- | --- | --- |
| `shop` | `shop.example.test`, `www.shop.example.test` | 6 days |
| `api` | `api.example.test` | 90 days |

The lab probes the shop's TLS listener and uses the API certificate as an unchanged control on disk. In step D it deliberately sends the API hostname to that same shop listener to test the error path.

## Run it

Use an unprivileged account on a clean, disposable Linux VM. The tested setup used Python 3.12, Certbot 5.12.1, OpenSSL 3.5.10, Pebble v2.8.0, Bash and GNU coreutils. We built Pebble with Go 1.26.5. You also need the Python `venv` module and pip.

Certbot can read `/etc/letsencrypt/cli.ini` even when `-c` points to an empty file. That system file could supply options such as a deploy hook. The lab checks the path before calling Certbot and stops if it exists or cannot be checked. Leave the host's configuration in place and use a clean VM if you see that message.

Save the three code blocks under [Lab files](#lab-files) as `two-certs.py`, `record-renewal.sh` and `check-leaf.sh` in a new directory. Start there. Dependency installation requires network access. The ACME directory and validation endpoints used by the lab are local.

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install 'certbot==5.12.1' 'dnslib==0.9.26'

GOBIN="$VIRTUAL_ENV/bin" go install \
  github.com/letsencrypt/pebble/v2/cmd/pebble@v2.8.0

python two-certs.py
```

The subprocesses run with a temporary home and XDG configuration directory. Certbot gets separate configuration, work and log directories. The script creates temporary keys and passes the test CA to the client in a file, leaving the system trust store unchanged. The temporary directory is removed on normal exit.

## Read the assertions

A successful run ends with `PASS`. A fresh run generates new certificates, so compare the relationships between values. The short prefixes below come from the full `sample-run.txt` output at the end of this guide. The assertions use the entire SHA-256 fingerprint.

```text
A  exit=0  hook=-  files changed this run=-
A  shop: disk=15:D1:62:88  TLS=15:D1:62:88  MATCH
B  exit=0  hook=shop  files changed this run=shop
B  hook names=shop.example.test www.shop.example.test
B  shop: disk=EC:6E:7A:9C  TLS=15:D1:62:88  DIFFERENT
C  shop: disk=EC:6E:7A:9C  TLS=EC:6E:7A:9C  MATCH
```

**A and B — same command, different eligibility.** After A, the fixture adds `renew_before_expiry = 7 days` only to the temporary `shop.conf`. That makes the six-day shop certificate due immediately. The command stays the same. The setting exists solely to make the experiment deterministic and would cause repeated renewals if left on a real six-day certificate.

**B and C — same files, different service state.** The deploy hook records the changed shop leaf but deliberately leaves the test service alone. In C, the test service creates a fresh `SSLContext`, calls `load_cert_chain` with the updated files and uses the new context for the next connection. No additional certificate order is needed.

**D — a negative control.** The client connects to the shop-only listener and checks the returned certificate against the API hostname. Hostname verification must fail. The helper returns `2` for an error, `1` for a verified but different leaf and `0` for a verified match. Those three codes belong to `check-leaf.sh`.

**E and F — dry runs.** An ordinary dry run leaves the deploy hook idle. Adding `--run-deploy-hooks` invokes it with the current active certificate. Both runs leave the two managed leaf files unchanged. The explicit loopback `--server` option keeps both tests on Pebble.

## What you can reuse

`record-renewal.sh` reads the public leaf from `RENEWED_LINEAGE` and appends one tab-separated record. The calling job supplies `RUN_LABEL` and an absolute `RENEWAL_LOG` path. The recorder exits quietly if both are absent and reports an error if only one is present. The lab places it in its own `renewal-hooks/deploy/` directory. `check-leaf.sh` only connects to loopback and verifies both trust and hostname before comparing fingerprints.

If you adapt the idea to a deployment with a CDN, several nodes or multiple certificate types, define the expected leaf for each connection first. The equality assertion in this lab is meaningful because there is exactly one intended shop leaf for the test client.

Further reading includes [Certbot's renewal behavior](https://eff-certbot.readthedocs.io/en/stable/using.html#renewing-certificates), [deploy hooks and dry runs](https://eff-certbot.readthedocs.io/en/stable/man/certbot.html) and [Python's TLS context](https://docs.python.org/3/library/ssl.html#ssl.SSLContext.load_cert_chain).

## Lab files

Use the copy button on each code block to keep the original indentation. The Python script calls both shell helpers by filename.

### `two-certs.py`

```python
#!/usr/bin/env python3
"""Reproduce two Certbot runs and a stale in-memory TLS leaf on loopback."""
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess as sp
import sys
import tempfile
import threading
import time
import urllib.request

from dnslib import A, QTYPE, RR
from dnslib.server import DNSServer, DNSLogger

HERE = Path(__file__).resolve().parent
ADDR = "127.0.0.1"
SHOP = "shop.example.test"
API = "api.example.test"
NAMES = {SHOP, "www." + SHOP, API}
SYSTEM_INI = Path("/etc/letsencrypt/cli.ini")


def require(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def check_system_config(path):
    # Certbot can also read its default files when -c names an empty file.
    try:
        path.lstat()
    except FileNotFoundError:
        return
    except OSError as exc:
        raise SystemExit(f"Cannot check {path}. Use a clean disposable Linux VM.") from exc
    raise SystemExit(f"Found {path}. Leave it in place and use a clean disposable Linux VM.")


def port():
    with socket.socket() as sock:
        sock.bind((ADDR, 0))
        return sock.getsockname()[1]


class LocalDNS:
    def resolve(self, request, _handler):
        response = request.reply()
        q = request.q
        if str(q.qname).rstrip(".").lower() in NAMES and q.qtype == QTYPE.A:
            response.add_answer(RR(q.qname, QTYPE.A, ttl=1, rdata=A(ADDR)))
        return response


def run_lab(d):
    env = dict(PATH=os.environ["PATH"], HOME=str(d), XDG_CONFIG_HOME=str(d),
               LC_ALL="C", PYTHONNOUSERSITE="1", NO_PROXY="127.0.0.1,localhost",
               PEBBLE_VA_NOSLEEP="1", PEBBLE_WFE_NONCEREJECT="0", PEBBLE_AUTHZREUSE="0",
               REQUESTS_CA_BUNDLE=str(d/"directory.pem"))

    def run(args, *, label=None, ok=(0,), limit=75):
        if args[0] == "certbot":
            check_system_config(SYSTEM_INI)
        child_env = env.copy()
        if label:
            child_env.update(RUN_LABEL=label, RENEWAL_LOG=str(d/"events.tsv"))
        p = sp.run(args, cwd=d, capture_output=True, text=True, timeout=limit,
                   env=child_env)
        require(p.returncode in ok, f"{args[0]} exited {p.returncode}\n{p.stdout}\n{p.stderr}")
        return p

    def fingerprint(path):
        return run(["openssl", "x509", "-in", path, "-noout", "-sha256",
                    "-fingerprint"]).stdout.strip().split("=", 1)[1]

    def tokens():
        return {k: fingerprint(live/k/"cert.pem") for k in ("shop","api")}

    def events(label):
        rows = [line.split("\t") for line in (d/"events.tsv").read_text().splitlines()]
        return [r for r in rows if r[1] == label]

    print(run(["certbot", "--version"]).stdout.strip(), run(["openssl","version"]).stdout.strip())
    run(["openssl","req","-x509","-newkey","ec","-pkeyopt","ec_paramgen_curve:prime256v1",
         "-nodes","-subj","/CN=localhost","-addext","subjectAltName=IP:127.0.0.1,DNS:localhost",
         "-days","1","-keyout","directory.key","-out","directory.pem"])
    dns = DNSServer(LocalDNS(), address=ADDR, port=0,
                    logger=DNSLogger(log="-request,-reply,-truncated,-error"))
    dns_port = dns.server.server_address[1]
    acme_port, admin_port, validation_port = port(), port(), port()
    require(len({acme_port, admin_port, validation_port}) == 3, "Run again to select new ports.")
    directory = f"https://{ADDR}:{acme_port}/dir"
    settings = {
        "listenAddress": f"{ADDR}:{acme_port}",
        "managementListenAddress": f"{ADDR}:{admin_port}",
        "certificate":"directory.pem", "privateKey":"directory.key",
        "httpPort":validation_port, "tlsPort":port(),
        "retryAfter":{"authz":1,"order":1},
        "profiles":{"default":{"description":"Lab API", "validityPeriod":7776000},
                    "shortlived":{"description":"Lab shop", "validityPeriod":518400}}}
    (d/"pebble.json").write_text(json.dumps({"pebble":settings}))
    dns.start_thread()
    with (d/"pebble.log").open("w") as log:
        pebble = sp.Popen(["pebble","-config","pebble.json","-dnsserver",f"{ADDR}:{dns_port}"],
                          env=env, cwd=d, stdout=log, stderr=sp.STDOUT)
    try:
        trust = ssl.create_default_context(cafile=str(d/"directory.pem"))
        fetch = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                           urllib.request.HTTPSHandler(context=trust))
        for _ in range(150):
            if pebble.poll() is not None:
                raise RuntimeError((d/"pebble.log").read_text()[-1200:])
            try:
                with fetch.open(directory, timeout=2) as res:
                    require(json.load(res)["newOrder"].startswith(f"https://{ADDR}:"), "Not local")
                break
            except OSError:
                time.sleep(.1)
        else:
            raise RuntimeError("Local directory unavailable")
        with fetch.open(f"https://{ADDR}:{admin_port}/roots/0", timeout=5) as res:
            (d/"root.pem").write_bytes(res.read())

        base = d/"state"
        live = base/"live"
        (d/"empty.ini").touch()
        common = ["-c", str(d/"empty.ini"),"--config-dir",str(base),"--work-dir",str(d/"work"),
                  "--logs-dir",str(d/"logs"),"--server",directory,"--non-interactive",
                  "--agree-tos","--email","ops@example.test"]
        # The local test CA validates real HTTP-01 challenges against the temporary listener.
        initial = ["certbot","certonly",*common,"--standalone","--preferred-challenges","http",
                   "--http-01-address",ADDR,"--http-01-port",str(validation_port)]
        run([*initial,"--cert-name","shop","--required-profile","shortlived",
             "-d",SHOP,"-d","www."+SHOP])
        run([*initial,"--cert-name","api","--required-profile","default","-d",API])
        hook = base/"renewal-hooks/deploy/40-receipt"
        hook.parent.mkdir(exist_ok=True,parents=True)
        shutil.copyfile(HERE/"record-renewal.sh",hook)
        hook.chmod(0o700)
        (d/"events.tsv").touch(mode=0o600)
        inventory = run(["certbot","certificates",*common]).stdout
        for name in ("shop","api"):
            require(f"Certificate Name: {name}" in inventory, "Check the certificate names")
        print("Inventory: shop (shop.example.test, www.shop.example.test) + api (api.example.test)")
        original = tokens()
        def load_shop():
            # Build a new context before switching future connections to it.
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(str(live/"shop/fullchain.pem"), str(live/"shop/privkey.pem"))
            return ctx
        current = load_shop()

        def probe(label, *, expected, name=SHOP):
            with socket.socket() as server:
                server.bind((ADDR,0))
                server.listen(1)
                server.settimeout(13)
                def accept():
                    try:
                        with server.accept()[0] as raw:
                            raw.settimeout(8)
                            with current.wrap_socket(raw, server_side=True) as ss:
                                ss.recv(1)
                    except OSError:
                        pass
                t = threading.Thread(target=accept,daemon=True)
                t.start()
                p = run(["bash", HERE/"check-leaf.sh",live/"shop/cert.pem",name,
                         str(server.getsockname()[1]),d/"root.pem"],ok=(expected,),limit=16)
                t.join(timeout=2)
                if expected != 2:
                    pair = [line.split("=",1)[1] for line in p.stdout.splitlines()[:2]]
                    require(pair[0] == tokens()["shop"], "Unexpected disk leaf")
                    if expected == 1:
                        require(pair[1] == original["shop"],"The server did not serve the original")
                    print(f"{label}  shop: disk={pair[0][:11]}  TLS={pair[1][:11]}  {p.stdout.splitlines()[-1]}")
                else:
                    require("hostname mismatch" in p.stderr.lower(), "Expected a hostname mismatch")
                    print(f"{label}  hostname verification failed as expected (exit 2)")

        renew = ["certbot","renew",*common,"--no-random-sleep-on-renew"]
        def renew_once(label,*extra):
            before = tokens()
            result = run(renew+list(extra),label=label)
            now = tokens()
            rows = events(label)
            changed = [n for n in sorted(now) if now[n]!=before[n]]
            seen = [Path(row[2]).name for row in rows]
            print(f"{label}  exit={result.returncode}  hook={','.join(seen) or '-'}  "
                  f"files changed this run={','.join(changed) or '-'}")
            return now, rows

        first, rows = renew_once("A")
        require(not rows and first == original, "Expected a clean skip")
        probe("A",expected=0)
        # Test fixture only. Edit the temporary shop renewal file so a six-day
        # certificate is immediately due. Never copy this threshold to a real job.
        conf = base/"renewal/shop.conf"
        conf.write_text("renew_before_expiry = 7 days\n" + conf.read_text())
        second, rows = renew_once("B")
        require(second["shop"] != first["shop"] and second["api"] == first["api"],
                "Expected shop to renew alone")
        require(len(rows)==1 and Path(rows[0][2])==live/"shop" and
                set(rows[0][3].split())=={SHOP, "www."+SHOP} and rows[0][4]==second["shop"],
                "Unexpected receipt")
        print("B  hook names=" + rows[0][3])
        probe("B", expected=1)
        current = load_shop()
        require(tokens()==second,"A reload should not replace files")
        probe("C",expected=0)
        probe("D",expected=2,name=API)
        # Explicit loopback --server keeps even the optional dry runs on Pebble.
        for label,flags in [("E",[]),("F",["--run-deploy-hooks"])]:
            current_files, rows = renew_once(label,"--cert-name","shop","--dry-run",*flags)
            require(current_files == second and len(rows) == len(flags), "Dry run changed state")
            if rows:
                require(rows[0][4] == second["shop"], "Dry run didn't use active leaf")
            print(f"{label}  dry run, hook fingerprint=" + (rows[0][4][:11] if rows else "-"))
        print("PASS  All comparisons used full SHA-256 fingerprints.")
    finally:
        pebble.terminate()
        try:
            pebble.wait(timeout=3)
        except sp.TimeoutExpired:
            pebble.kill()
            pebble.wait()
        dns.stop()
        dns.server.server_close()


if __name__ == "__main__":
    os.umask(0o077)
    require(sys.platform.startswith("linux"), "Run this lab on Linux.")
    check_system_config(SYSTEM_INI)
    for cmd in ("certbot","pebble","openssl","bash","timeout"):
        require(shutil.which(cmd), f"Missing {cmd}")
    with tempfile.TemporaryDirectory(prefix="two-certs-") as tmp:
        run_lab(Path(tmp))
```

### `record-renewal.sh`

```sh
#!/bin/sh
# Only the job that opts in supplies these variables.
set -eu
if [ -z "${RUN_LABEL:-}" ] && [ -z "${RENEWAL_LOG:-}" ]; then
  exit 0
fi
umask 077
: "${RENEWED_LINEAGE:?}" "${RENEWED_DOMAINS:?}"
: "${RENEWAL_LOG:?Set a protected log path}" "${RUN_LABEL:?Set a run label}"
case "$RENEWAL_LOG" in
  /*) ;;
  *) echo 'Use an absolute log path' >&2; exit 2 ;;
esac
leaf="$RENEWED_LINEAGE/cert.pem"
fp=$(openssl x509 -in "$leaf" -noout -sha256 -fingerprint)
end=$(openssl x509 -in "$leaf" -noout -enddate)
printf '%s\t%s\t%s\t%s\t%s\t%s\n' \
  "$(date -u +%FT%TZ)" "$RUN_LABEL" "$RENEWED_LINEAGE" \
  "$RENEWED_DOMAINS" "${fp#*=}" "${end#*=}" >> "$RENEWAL_LOG"
```

### `check-leaf.sh`

```bash
#!/usr/bin/env bash
# Compare one expected PEM leaf against a fresh, verified local TLS connection.
# stdout = comparison. stderr = diagnostics. Exit 0 match, 1 mismatch, 2 error.
set -u -o pipefail
if [[ $# != 4 ]]; then
  echo "Usage: $0 LOCAL_CERT HOST PORT TRUSTED_CA_PEM" >&2
  exit 2
fi
file=$1 host=$2 port=$3 ca=$4
if [[ ! "$port" =~ ^[0-9]{1,5}$ || -z "$host" ]]; then
  echo 'Bad hostname or port' >&2
  exit 2
fi
expected=$(openssl x509 -in "$file" -noout -sha256 -fingerprint) || exit 2
observed=$(
  timeout -k 1s 10s openssl s_client \
    -connect "127.0.0.1:$port" -servername "$host" \
    -verify_hostname "$host" -verify_return_error \
    -CAfile "$ca" -showcerts </dev/null |
  openssl x509 -noout -sha256 -fingerprint
) || exit 2
[[ -n "$expected" && -n "$observed" ]] || exit 2
printf 'expected=%s\nobserved=%s\n' "${expected#*=}" "${observed#*=}"
if [[ "$expected" == "$observed" ]]; then
  echo MATCH
  exit 0
fi
echo DIFFERENT
exit 1
```

### `sample-run.txt`

```text
certbot 5.12.1 OpenSSL 3.5.10 1 Dec 2026 (Library: OpenSSL 3.5.10 1 Dec 2026)
Inventory: shop (shop.example.test, www.shop.example.test) + api (api.example.test)
A  exit=0  hook=-  files changed this run=-
A  shop: disk=15:D1:62:88  TLS=15:D1:62:88  MATCH
B  exit=0  hook=shop  files changed this run=shop
B  hook names=shop.example.test www.shop.example.test
B  shop: disk=EC:6E:7A:9C  TLS=15:D1:62:88  DIFFERENT
C  shop: disk=EC:6E:7A:9C  TLS=EC:6E:7A:9C  MATCH
D  hostname verification failed as expected (exit 2)
E  exit=0  hook=-  files changed this run=-
E  dry run, hook fingerprint=-
F  exit=0  hook=shop  files changed this run=-
F  dry run, hook fingerprint=EC:6E:7A:9C
PASS  All comparisons used full SHA-256 fingerprints.
```
