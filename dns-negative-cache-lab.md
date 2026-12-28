# Reproduce a cached NXDOMAIN with two independent Unbound resolvers

This lab answers a question that’s hard to settle from a client trace alone. When a resolver says a newly created hostname is missing, did it ask the authoritative server again?

One Python process runs a minimal UDP authority on an ephemeral IPv4 loopback port and creates two independent [libunbound contexts](https://unbound.docs.nlnetlabs.nl/en/latest/manpages/libunbound.html). Only the early context looks up `go.lab.example.` before the A record exists. The late context serves as the control. The script counts matching queries arriving at the authority during each sample.

## Requirements

Use Linux with Python 3.10 or newer, `libunbound.so.8` and the Python dependency below. The reference run used Python 3.12, libunbound 1.26.3 and dnslib 0.9.26. Debian 13 packages the runtime library as [libunbound8](https://packages.debian.org/trixie/libunbound8). The lab does not require a running Unbound service, a domain account or port 53.

Save the Python block under **Lab source** as `negative_cache.py`. From that directory run the following commands. Allow about 92 seconds per run and keep Python assertions enabled.

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install dnslib==0.9.26
python negative_cache.py
```

## Read the trace

The first query to the authority for the zone SOA establishes the configured TTL and MINIMUM. The next two samples establish the original negative response and a fresh cache entry. The script publishes a direct A record five seconds into the run. Times below are rounded to whole seconds from the start.

| Elapsed | Source | Question | Result | Matching queries received by authority |
| --- | --- | --- | --- | --- |
| 0 s | Early | A | NXDOMAIN, SOA TTL 90 | 1 |
| 5 s | Authority | A | 192.0.2.42, TTL 60 | 1 |
| 5 s | Early | A | NXDOMAIN, SOA TTL 85 | 0 |
| 5 s | Late | A | 192.0.2.42, TTL 60 | 1 |
| 5 s | Authority | AAAA | NOERROR with no AAAA and an SOA | 1 |
| 35 s | Early | A | NXDOMAIN, SOA TTL 55 | 0 |
| 70 s | Early | A | NXDOMAIN, SOA TTL 20 | 0 |
| 92 s | Early | A | 192.0.2.42, TTL 60 | 1 |

Each count covers one call and matches both the owner name and query type. A direct query increments the counter too. Focus on the early resolver’s rows. If a new request for that A record reaches the authority at 35 seconds, the cache-hit assertion fails.

## Change one part of the experiment

```bash
python negative_cache.py --short-a
python negative_cache.py --swap-soa
```

The first variation lowers the new A record’s TTL to five seconds. In our run the early resolver still returned NXDOMAIN at 70 seconds and received an address with a five-second TTL at the 92-second check.

The second variation changes the SOA TTL from 300 to 90 and the MINIMUM from 90 to 300. The negative answer started at 90 seconds in both configurations. The small authority implements the [RFC 2308 TTL rule](https://www.rfc-editor.org/rfc/rfc2308.html#section-5) explicitly. What we measure independently is how Unbound uses the response and when it contacts the authority again.

## Lab source

```python
"""An isolated A-record publication test. Python 3.10+, libunbound.so.8, dnslib."""
import argparse
import ctypes as c
import socketserver
import threading
import time
from contextlib import contextmanager
from dnslib import A, DNSRecord, NS, QTYPE, RCODE, RR, SOA

ZONE = "lab.example."
NAME = "go." + ZONE
NS1 = "ns." + ZONE
IP = "192.0.2.42"
cli = argparse.ArgumentParser(description=__doc__)
cli.add_argument("--short-a", action="store_true", help="use a 5 s A TTL")
cli.add_argument("--swap-soa", action="store_true", help="swap SOA TTL and MINIMUM")
args = cli.parse_args()
if not __debug__:
    raise SystemExit("Run without -O so the checks execute.")
SOA_TTL, MINIMUM = (90, 300) if args.swap_soa else (300, 90)
A_TTL = 5 if args.short_a else 60
NEG = min(SOA_TTL, MINIMUM)
published = threading.Event()
hits = []


def reply(q):
    r = q.reply(aa=1, ra=0)
    name, kind = str(q.q.qname).lower(), q.q.qtype
    live = published.is_set()
    soa = SOA(NS1, "hostmaster." + ZONE,
              (2 if live else 1, 3600, 600, 86400, MINIMUM))
    if name == ZONE and kind == QTYPE.SOA:
        r.add_answer(RR(ZONE, kind, ttl=SOA_TTL, rdata=soa))
    elif name == ZONE and kind == QTYPE.NS:
        r.add_answer(RR(ZONE, kind, ttl=300, rdata=NS(NS1)))
    elif name == NS1 and kind == QTYPE.A:
        r.add_answer(RR(NS1, kind, ttl=300, rdata=A("127.0.0.1")))
    elif live and name == NAME and kind == QTYPE.A:
        r.add_answer(RR(NAME, kind, ttl=A_TTL, rdata=A(IP)))
    else:
        if name not in (ZONE, NS1) and not (live and name == NAME):
            r.header.rcode = RCODE.NXDOMAIN
        r.add_auth(RR(ZONE, QTYPE.SOA, ttl=NEG, rdata=soa))
    hits.append((name, kind))
    return r


class Authority(socketserver.BaseRequestHandler):
    def handle(self):
        wire, sock = self.request
        sock.sendto(reply(DNSRecord.parse(wire)).pack(), self.client_address)


# Public fields of struct ub_result up to answer_len. Unbound owns the object.
class Result(c.Structure):
    _fields_ = [("qname", c.c_char_p), ("qtype", c.c_int), ("qclass", c.c_int),
                ("data", c.c_void_p), ("lengths", c.c_void_p),
                ("canonname", c.c_char_p), ("rcode", c.c_int),
                ("answer_packet", c.c_void_p), ("answer_len", c.c_int)]


lib = c.CDLL("libunbound.so.8")
ptr, string, num = c.c_void_p, c.c_char_p, c.c_int
answer = c.POINTER(Result)
for func, result, args in [
    ("ub_version", string, []), ("ub_ctx_create", ptr, []),
    ("ub_ctx_delete", None, [ptr]), ("ub_strerror", string, [num]),
    ("ub_ctx_set_option", num, [ptr, string, string]),
    ("ub_ctx_set_stub", num, [ptr, string, string, num]),
    ("ub_resolve", num, [ptr, string, num, num, c.POINTER(answer)]),
    ("ub_resolve_free", None, [answer])
]:
    fn = getattr(lib, func)
    fn.restype, fn.argtypes = result, args


def check(code):
    if code:
        raise RuntimeError(lib.ub_strerror(code).decode())


@contextmanager
def resolver(port):
    ctx = lib.ub_ctx_create()
    if not ctx:
        raise MemoryError("ub_ctx_create")
    try:
        for opt, value in [
            ("do-not-query-localhost:", "no"),
            ("module-config:", "iterator"), ("qname-minimisation:", "no"),
            ("do-ip6:", "no"), ("serve-expired:", "no"), ("prefetch:", "no")
        ]:
            check(lib.ub_ctx_set_option(ctx, opt.encode(), value.encode()))
        check(lib.ub_ctx_set_stub(ctx, ZONE.encode(), f"127.0.0.1@{port}".encode(), 0))

        def resolve(name, kind):
            obj = answer()
            check(lib.ub_resolve(ctx, name.encode(), kind, 1, c.byref(obj)))
            try:
                res = obj.contents
                if not res.answer_packet:
                    raise RuntimeError(f"missing DNS packet, rcode {res.rcode}")
                return DNSRecord.parse(c.string_at(res.answer_packet, res.answer_len))
            finally:
                lib.ub_resolve_free(obj)
        yield resolve
    finally:
        lib.ub_ctx_delete(ctx)


def run(port):
    def direct(name, kind):
        q = DNSRecord.question(name, QTYPE[kind])
        q.header.rd = 0
        return DNSRecord.parse(q.send("127.0.0.1", port, timeout=2))

    def at(offset):
        time.sleep(max(0, t0 + offset - time.monotonic()))

    def sample(label, query, status, kind=QTYPE.A, name=NAME, upstream=None):
        before = len(hits)
        r = query(name, kind)
        elapsed = time.monotonic() - t0
        new = hits[before:].count((name, kind))
        print(f"\n+{elapsed:06.2f}s  {label}  {name} {QTYPE[kind]}  authority_hits={new}")
        print(r, flush=True)
        assert r.header.rcode == status
        assert query is not direct or r.header.aa
        if upstream is not None:
            assert new == upstream, (new, upstream)
        if status == RCODE.NXDOMAIN or kind == QTYPE.AAAA:
            assert not r.rr and r.auth[0].rtype == QTYPE.SOA
            return r.auth[0].ttl
        if kind == QTYPE.A:
            assert str(r.rr[0].rdata) == IP
        return r.rr[0].ttl

    print("libunbound", lib.ub_version().decode())
    print(f"SOA_TTL={SOA_TTL} MINIMUM={MINIMUM} A_TTL={A_TTL}")
    ok, nx = RCODE.NOERROR, RCODE.NXDOMAIN
    with resolver(port) as early, resolver(port) as late:
        t0 = time.monotonic()
        assert sample("authority", direct, ok, QTYPE.SOA, ZONE) == SOA_TTL
        assert sample("authority", direct, nx) == NEG
        initial = sample("early", early, nx, upstream=1)
        assert NEG - 1 <= initial <= NEG
        at(5)
        published.set()
        assert sample("authority", direct, ok) == A_TTL
        now = sample("early", early, nx, upstream=0)
        assert A_TTL - 1 <= sample("late", late, ok, upstream=1) <= A_TTL
        assert sample("authority", direct, ok, QTYPE.AAAA) == NEG
        at(35)
        middle = sample("early", early, nx, upstream=0)
        at(70)
        remaining = sample("early", early, nx, upstream=0)
        assert initial > now > middle > remaining > 0
        at(NEG + 2)
        assert A_TTL - 1 <= sample("early", early, ok, upstream=1) <= A_TTL
        print("\nPASS")


if __name__ == "__main__":
    with socketserver.UDPServer(("127.0.0.1", 0), Authority) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            run(server.server_address[1])
        finally:
            server.shutdown()
            worker.join()
```

## What the checks establish

A passing run shows that a resolver with the earlier negative answer can keep using it while another resolver obtains the new record. The AAAA check demonstrates the distinct NODATA case at an existing name.

The lab intentionally uses a single unsigned stub zone, the iterator module, small UDP responses and no prefetch or stale serving. The authority only implements the records needed by this experiment. Keep it on loopback. Public resolvers can have additional forwarding layers and different cache policies.

If timing assertions fail, first check whether the process was paused, the host went to sleep or a local policy interfered with loopback traffic. Compare the elapsed timestamps and `authority_hits` values. The final check samples the cache after the expected expiry, so it does not identify the exact instant at which the entry expired.
