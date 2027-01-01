"""Attacks on a running DDD: requests that must be refused and must never stop the server.

    python blood/drill/attack_checks.py [image]        (default ddd:drill)

Starts three containers from the image: one without a password, one with, and one where nobody has chosen one yet. They get no Docker socket, so nothing here can
touch the containers on this machine. All are removed at the end.
"""
import concurrent.futures, gzip, hashlib, io, json, os, re, socket, subprocess, sys, tarfile, tempfile, time, urllib.error, urllib.request

IMAGE = sys.argv[1] if len(sys.argv) > 1 else "ddd:drill"
OPEN, LOCKED, FRESH = 18091, 18092, 18090
failed = []


def check(name, good, seen=""):
    print("ok  " if good else "FAIL", name, "" if good else repr(seen)[:300], flush=True)
    if not good:
        failed.append(name)


def docker(*a):
    return subprocess.run(["docker", *a], capture_output=True, text=True, encoding="utf-8")


def raw(port, data, wait=5):
    s = socket.create_connection(("127.0.0.1", port), 5)
    s.settimeout(wait)
    try:
        s.sendall(data)
        out = b""
        while chunk := s.recv(65536):
            out += chunk
    except OSError:
        pass
    s.close()
    return out


def call(port, method, path, body=None, **headers):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=body, method=method, headers={k.replace("_", "-"): v for k, v in headers.items()})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.read(), r.headers
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers
    except OSError as e:
        return 0, repr(e).encode(), {}


def drip(port, path, token):
    """Upload a byte now and then, and wait for the answer."""
    s = socket.create_connection(("127.0.0.1", port), 5)
    t, out = time.time(), b""
    try:
        s.sendall(f"POST {path} HTTP/1.1\r\nHost: localhost\r\nAuthorization: {token}\r\nContent-Length: 1000000\r\n\r\n".encode())
        s.settimeout(3)
        while not out and time.time() - t < 90:
            s.sendall(b"x")
            try:
                out = s.recv(4096)
            except socket.timeout:
                pass
    except OSError:
        pass
    s.close()
    return out, time.time() - t


def alive(port):
    return call(port, "GET", "/api/health")[0] == 200


def archive(extra=(), big=0):
    """A small but valid archive. `extra`: more (TarInfo, bytes) entries."""
    record = json.dumps({"identity": {"name": "web"}, "image": {"name": "alpine:3.19"}, "config": {"env": ["DB_PASSWORD=topsecret1"], "labels": {}}, "host_config": {}, "mounts": []}).encode()
    files = {"golden_record.json": record, "data/volumes/v/blob": os.urandom(big)}
    files["checksums.sha256"] = "".join(f"{hashlib.sha256(d).hexdigest()}  {n}\n" for n, d in files.items()).encode()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as t:
        for n, d in files.items():
            i = tarfile.TarInfo(n)
            i.size = len(d)
            t.addfile(i, io.BytesIO(d))
        for i, d in extra:
            i.size = len(d)
            t.addfile(i, io.BytesIO(d))
    return gzip.compress(buf.getvalue(), 1)


def link(name, target):
    i = tarfile.TarInfo(name)
    i.type, i.linkname = tarfile.SYMTYPE, target
    return i


def main():
    names = {OPEN: "ddd-attack-open", LOCKED: "ddd-attack-locked", FRESH: "ddd-attack-fresh"}
    for n in names.values():
        docker("rm", "-f", "-v", n)
    docker("run", "-d", "--name", names[OPEN], "-p", f"127.0.0.1:{OPEN}:8080", "-v", "/backups", "-e", "DDD_AUTH=off", IMAGE)
    docker("run", "-d", "--name", names[FRESH], "-p", f"127.0.0.1:{FRESH}:8080", "-v", "/backups", IMAGE)
    docker("run", "-d", "--name", names[LOCKED], "-p", f"127.0.0.1:{LOCKED}:8080", "-v", "/backups",
           "-e", "DDD_PASSWORD=right-password", "-e", "DDD_API_TOKEN=full-token-123456", "-e", "DDD_READONLY_TOKEN=read-token-123456", "-e", "DDD_ENCRYPTION_PASSPHRASE=four random words here",
           "-e", "DDD_S3_ENDPOINT=http://127.0.0.1:1", "-e", "DDD_S3_BUCKET=b", "-e", "DDD_S3_ACCESS_KEY=topsecret5", "-e", "DDD_S3_SECRET_KEY=topsecret6", IMAGE)
    try:
        for p in names:
            for _ in range(50):
                if alive(p):
                    break
                time.sleep(0.2)
            check(f"{names[p]} starts", alive(p), docker("logs", names[p]).stdout)
        first_visit(names[FRESH], names[LOCKED])
        run()
        for p, n in names.items():
            state = docker("inspect", "-f", "{{.State.Running}} {{.RestartCount}}", n).stdout.strip()
            check(f"{n} never stopped", state == "true 0" and alive(p), state)
    finally:
        for n in names.values():
            docker("rm", "-f", "-v", n)
    print("\nall passed" if not failed else f"\n{len(failed)} failed: {failed}")
    sys.exit(bool(failed))


def first_visit(fresh, locked):
    """Until somebody has chosen a password, DDD does nothing for anybody. After that, only whoever knows it counts."""
    status = lambda port=FRESH, **who: json.loads(call(port, "GET", "/api/auth/status", **who)[1])
    choose = lambda password, port=FRESH, current=None, **who: call(port, "POST", "/api/auth/password", json.dumps({"password": password, **({"current": current} if current else {})}).encode(), **who)
    login = lambda password: call(FRESH, "POST", "/api/auth/login", json.dumps({"password": password}).encode())
    cookie = lambda s: {"Cookie": s[2].get("Set-Cookie", "").split(";")[0]}
    listed = lambda who: call(FRESH, "GET", "/api/backups", **who)[0]

    s = status()
    check("a new DDD asks for a password", s["setup_needed"] and not s["authenticated"] and not s["auth_enabled"], s)
    for method, path in (("GET", "/api/backups"), ("GET", "/api/containers"), ("GET", "/metrics"), ("GET", "/api/events"), ("POST", "/api/backup/container"), ("POST", "/mcp"), ("POST", "/api/settings")):
        s = call(FRESH, method, path, None if method == "GET" else b"{}")
        check(f"and does nothing until then: {method} {path}", s[0] == 401, s)
    check("an empty password does not log in", (s := login(""))[0] == 401, s)
    check("another web page cannot choose it", (s := choose("a stranger's password", Origin="https://evil.example"))[0] == 403, s)
    check("nor can one under a name of its own", (s := choose("a stranger's password", Host="evil.example", Origin="http://evil.example"))[0] == 403, s)
    for bad in ("", "short", "ééééééé", "x" * 2000):
        check(f"a password of {len(bad)} letters is refused", (s := choose(bad))[0] == 400, s)
    for body in (b"", b"[]", b'{"password":12345678}', b'{"password":null}', b"\xff\xfe"):
        check(f"so is {body!r}", (s := call(FRESH, "POST", "/api/auth/password", body))[0] == 400, s)
    check("nothing was chosen by that", status()["setup_needed"])

    with concurrent.futures.ThreadPoolExecutor(6) as pool:
        said = list(pool.map(lambda i: (f"password number {i}", choose(f"password number {i}")), range(6)))
    won = [(p, s) for p, s in said if s[0] == 200]
    check("of six at the same time, one chooses it", len(won) == 1 and all(s[0] in (200, 401, 409) for _, s in said), [s[:2] for _, s in said])
    password, s = won[0]
    first = cookie(s)
    check("whoever did is logged in", "HttpOnly" in s[2]["Set-Cookie"] and "SameSite=Strict" in s[2]["Set-Cookie"] and listed(first) == 200, s)
    check("nobody else is", listed({}) == 401 and not status()["setup_needed"] and status()["auth_enabled"], status())
    check("the next stranger cannot choose another", (s := choose("a stranger's password"))[0] == 401, s)
    s = [login(p)[0] for p in (password, password + "x", "")]
    check("only that password logs in", s == [200, 401, 401], s)
    kept = docker("exec", fresh, "/ddd", "config", "export").stdout
    check("no copy of the settings holds it", kept and "scrypt" not in kept and password not in kept, kept)
    check("nor does an answer of DDD", b"scrypt" not in call(FRESH, "GET", "/api/health", **first)[1] + call(FRESH, "GET", "/api/audit", **first)[1])

    check("another one takes the current one", (s := choose("another password", **first))[0] == 403 and (s := choose("another password", current="wrong", **first))[0] == 403, s)
    s = choose("another password", current=password, **first)
    second = cookie(s)
    check("with it, the password changes", s[0] == 200 and listed(second) == 200, s)
    check("and all others are logged out", listed(first) == 401 and login(password)[0] == 401 and login("another password")[0] == 200)
    docker("restart", "-t", "2", fresh)
    for _ in range(50):
        if alive(FRESH):
            break
        time.sleep(0.2)
    check("a restart keeps the password", login("another password")[0] == 200 and not status()["setup_needed"])

    s = docker("exec", fresh, "/ddd", "password", "reset")
    check("whoever may use docker exec can reset it", s.returncode == 0 and status()["setup_needed"], (s.stdout, s.stderr))
    check("which logs everybody out", listed(second) == 401 and login("another password")[0] == 401)
    check("and somebody chooses the next one", (s := choose("the third password"))[0] == 200 and listed(cookie(s)) == 200, s)

    s = choose("a stranger's password", LOCKED), choose("a stranger's password", LOCKED, Authorization="Bearer full-token-123456")
    check("DDD_PASSWORD cannot be replaced from outside", s[0][0] == 401 and s[1][0] == 409, s)
    s = docker("exec", locked, "/ddd", "password", "reset")
    check("nor reset", s.returncode == 1 and "DDD_PASSWORD" in s.stderr, (s.stdout, s.stderr))
    check("DDD_AUTH=off asks nobody", not (s := status(OPEN))["setup_needed"] and s["password_from"] == "off" and call(OPEN, "GET", "/api/backups")[0] == 200, s)
    check("and takes no password", (s := choose("a stranger's password", OPEN))[0] == 409, s)


def run():
    full, ro = {"Authorization": "Bearer full-token-123456"}, {"Authorization": "Bearer read-token-123456"}

    # An archive that fails its check gives away no more than a good one. Uploaded names are not encrypted ones.
    bad = bytearray(gzip.decompress(archive()))
    at = bad.index(b"checksums.sha256")
    bad[bad.index(b"  golden_record.json", at) - 1] ^= 1
    call(LOCKED, "POST", "/api/backups/upload?filename=damaged_1750000009.tar.gz", gzip.compress(bytes(bad)), **full)
    ask = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "ddd_preflight_restore", "arguments": {"archive_filename": "damaged_1750000009.tar.gz"}}}).encode()
    seen, hidden = call(LOCKED, "POST", "/mcp", ask, **full)[1], call(LOCKED, "POST", "/mcp", ask, **ro)[1]
    check("the full token sees what a damaged archive holds", b"topsecret1" in seen, seen)
    check("the read-only token gets no secrets of a damaged archive", b"isError" in hidden and b"topsecret1" not in hidden, hidden)
    call(LOCKED, "DELETE", "/api/backups/damaged_1750000009.tar.gz", **full)

    # Requests that ended the process once
    for p in (OPEN, LOCKED):
        for h in ("aaaaaaé1234", "Bearer é", "é", "Bearer "):
            raw(p, f"GET /api/health HTTP/1.1\r\nHost: localhost\r\nAuthorization: {h}\r\nCookie: ddd_session=é.é-é\r\n\r\n".encode())
        check("odd login headers do no harm", alive(p))
    for spec in ("5é", "99999999999999999999h", "*/0 * * * *", "*/18446744073709551615 * * * *", "\\u0000"):
        b = f'{{"id":"","target_kind":"container","target_name":"x","schedule":"{spec}","enabled":true}}'.encode()
        st = call(OPEN, "POST", "/api/schedules", b)[0]
        check(f"schedule {spec!r} is refused", st == 400, st)
    for path in ("/api/auth/login", "/api/restore/preflight", "/mcp"):
        call(OPEN, "POST", path, b"[" * 15000)
    call(OPEN, "GET", "/api/backups/%F0%9F/inspect")
    call(OPEN, "GET", "/api/backups/%/download?x=%é".encode().decode("latin-1").replace("\u00c3\u00a9", "%C3"))
    check("nested JSON and broken escapes do no harm", alive(OPEN))

    # Malformed HTTP
    def status(port, head, body=b""):
        return raw(port, head.encode() + b"\r\n\r\n" + body)[9:12]
    for name, head in {
        "two Host headers": "GET /api/health HTTP/1.1\r\nHost: localhost\r\nHost: evil.example",
        "two lengths": "POST /mcp HTTP/1.1\r\nHost: localhost\r\nContent-Length: 2\r\nContent-Length: 3",
        "a chunked body": "POST /mcp HTTP/1.1\r\nHost: localhost\r\nTransfer-Encoding: chunked",
        "a length that is no number": "POST /mcp HTTP/1.1\r\nHost: localhost\r\nContent-Length: -1",
    }.items():
        check(f"{name}: 400", (s := status(OPEN, head)) == b"400", s)
    s = status(OPEN, "POST /mcp HTTP/1.1\r\nHost: localhost\r\nContent-Length: 99999999")
    check("a huge JSON body: 413", s == b"413", s)

    # Another site in the user's browser
    s = status(OPEN, "GET /api/backups HTTP/1.1\r\nHost: evil.example:8080")
    check("without a password, a foreign host name: 403", s == b"403", s)
    s = call(OPEN, "POST", "/api/settings", b"{}", Origin="http://evil.example")[0]
    check("a foreign Origin: 403", s == 403, s)
    h = call(OPEN, "GET", "/")[2]
    check("pages cannot be framed", h.get("X-Frame-Options") == "DENY" and "frame-ancestors 'none'" in h.get("Content-Security-Policy", ""), h)

    # Login
    check("health says little without a login", b"docker" not in call(LOCKED, "GET", "/api/health")[1])
    seen = call(LOCKED, "GET", "/llms.txt")
    check("the guide for agents needs no login", seen[0] == 200 and b"## REST API Endpoints" in seen[1] and b"POST /api/auth/login" in seen[1], seen)
    check("it is the same for everyone, so it says nothing about this DDD", seen[1] == call(LOCKED, "GET", "/llms.txt", **full)[1] == call(OPEN, "GET", "/llms.txt")[1])
    said = docker("run", "--rm", "--network", "none", IMAGE, "llms")
    check("ddd llms prints it without Docker or a backup folder", said.returncode == 0 and said.stdout.strip() == seen[1].decode().strip(), (said.returncode, said.stdout[:200], said.stderr))
    check("ddd llms takes nothing else", all(docker("run", "--rm", IMAGE, "llms", x).returncode == 2 for x in ("now", "--nope")))
    check("A mistyped command changes nothing", all(docker("run", "--rm", IMAGE, *x.split()).returncode == 2 for x in ("containers --nope", "settings set web --skip-media", "settings set stack:a --exclude tv", "schedule add --all --every soon", "schedule add --all --every 6h --exclude /tv", "schedule rm")))
    for method, path in (("GET", "/api/containers"), ("GET", "/metrics"), ("POST", "/mcp"), ("POST", "/llms.txt"), ("GET", "/llms.txt/")):
        check(f"{method} {path} still needs a login", (s := call(LOCKED, method, path, None if method == "GET" else b"{}")[0]) == 401, s)
    s = call(LOCKED, "POST", "/api/auth/login", b'{"password":"right-password"}', Origin="http://evil.example")[0]
    check("a login from another web page: 403", s == 403, s)
    st, _, h = call(LOCKED, "POST", "/api/auth/login", b'{"password":"right-password"}', Origin=f"http://127.0.0.1:{LOCKED}")
    cookie = h.get("Set-Cookie", "").split(";")[0]
    check("login works", st == 200 and call(LOCKED, "GET", "/api/backups", Cookie=cookie)[0] == 200, st)
    call(LOCKED, "POST", "/api/auth/logout", b"", Cookie=cookie)
    s = call(LOCKED, "GET", "/api/backups", Cookie=cookie)[0]
    check("a cookie is useless after logout", s == 401, s)

    # Archives
    def upload(port, name, data, **h):
        return call(port, "POST", f"/api/backups/upload?filename={name}", data, **h)[0]
    good = archive(big=1000)
    check("upload works", (s := upload(LOCKED, "web_1.tar.gz", good, **full)) == 200, s)
    check("an upload never replaces an archive", (s := upload(LOCKED, "web_1.tar.gz", good, **full)) == 409, s)
    dripped = concurrent.futures.ThreadPoolExecutor(1).submit(drip, LOCKED, "/api/backups/upload?filename=slow_1.tar.gz", full["Authorization"])
    big = raw(LOCKED, f"POST /api/backups/upload?filename=huge_1.tar.gz HTTP/1.1\r\nHost: localhost\r\nAuthorization: {full['Authorization']}\r\nContent-Length: {1 << 60}\r\n\r\n".encode())
    check("an upload that cannot fit is refused at once", b" 507 " in big[:40], big[:300])
    check("a read-only token cannot upload", (s := upload(LOCKED, "web_2.tar.gz", good, **ro)) == 403, s)
    seen = call(LOCKED, "GET", "/api/backups/web_1.tar.gz/inspect", **full)
    check("inspect works and shows the record", seen[0] == 200 and b"topsecret1" in seen[1], seen)
    for name, ans in {
        "inspect": call(LOCKED, "GET", "/api/backups/web_1.tar.gz/inspect", **ro),
        "MCP inspect": call(LOCKED, "POST", "/mcp", json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "ddd_inspect_backup", "arguments": {"archive_filename": "web_1.tar.gz"}}}).encode(), **ro),
        "MCP preflight": call(LOCKED, "POST", "/mcp", json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "ddd_preflight_restore", "arguments": {"archive_filename": "web_1.tar.gz"}}}).encode(), **ro),
        "preflight": call(LOCKED, "POST", "/api/restore/preflight", b'{"archive_filename":"web_1.tar.gz"}', **ro),
    }.items():
        check(f"read-only {name} hides passwords", ans[0] == 200 and b"topsecret1" not in ans[1], ans)
    call(LOCKED, "POST", "/api/settings", b'{"notify_url":"https://x.example/topsecret2","notify_auth":"topsecret3"}', **full)
    s = call(LOCKED, "POST", "/api/schedules", b'{"id":"","target_kind":"all","schedule":"0 3 1 1 *","ping_url":"https://x.example/topsecret4"}', **full)
    check("a job with a heartbeat is saved", s[0] == 200, s)
    seen = [call(LOCKED, "GET", p, **ro)[1] for p in ("/api/settings", "/api/schedules")]
    seen.append(call(LOCKED, "POST", "/mcp", json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "ddd_list_schedules", "arguments": {}}}).encode(), **ro)[1])
    check("read-only hides the addresses and logins for messages", b"topsecret" not in b"".join(seen) and b"ping_url" in seen[1], seen)
    check("nobody sees the login again", b"topsecret3" not in call(LOCKED, "GET", "/api/settings", **full)[1])
    check("a login that smuggles in a header is refused", call(LOCKED, "POST", "/api/settings", b'{"notify_auth":"a\\r\\nHost: b"}', **full)[0] == 400)
    seen = [call(LOCKED, "GET", p, **full)[1] for p in ("/api/offsite", "/api/offsite/archives", "/api/health", "/api/settings", "/api/audit")]
    check("the login of the bucket is shown to nobody", b"127.0.0.1:1/b/" in seen[0] and not any(w in s for s in seen for w in (b"topsecret5", b"topsecret6")), seen)
    own = b'{"target":"container:web","pre_exec":"login -p topsecret7","post_exec":"logout topsecret8"}'
    check("read-only cannot set commands for a container", (s := call(LOCKED, "POST", "/api/container-settings", own, **ro)[0]) == 403, s)
    check("a login is needed for it", (s := call(LOCKED, "POST", "/api/container-settings", own)[0]) == 401, s)
    check("nor from another web page", (s := call(OPEN, "POST", "/api/container-settings", own, Origin="http://evil.example")[0]) == 403, s)
    check("commands for a container are saved", (s := call(LOCKED, "POST", "/api/container-settings", own, **full))[0] == 200, s)
    seen = [call(LOCKED, "GET", p, **ro) for p in ("/api/container-settings", "/api/config/export", "/api/audit", "/api/history")]
    check("read-only does not see them", seen[0][0] == 200 and b"********" in seen[0][1] and not any(b"topsecret" in s[1] for s in seen), seen)
    check("read-only cannot ask for them", b"topsecret" not in (s := call(LOCKED, "GET", "/api/config/export?secrets=1", **ro))[1], s)
    check("full access sees them", b"topsecret7" in call(LOCKED, "GET", "/api/container-settings", **full)[1])
    for bad in (b'{"target":"stack:blog","pre_exec":"id"}', b'{"target":"container:web","pre_exec":"a\\u0000b"}', b'{"target":"container:web","pre_exec":"id","exec_timeout_s":99999999}', b'{"target":"container:web","pre_exec":["id"]}'):
        check(f"commands that cannot be are refused: {bad[:60]}", (s := call(LOCKED, "POST", "/api/container-settings", bad, **full)[0]) == 400, s)
    check("metrics need a login", (s := call(LOCKED, "GET", "/metrics"))[0] == 401 and b"ddd_" not in s[1], s)
    check("a wrong token gets none", (s := call(LOCKED, "GET", "/metrics", Authorization="Bearer nope"))[0] == 401, s)
    check("nor does a page under a foreign name", (s := call(OPEN, "GET", "/metrics", Host="evil.example"))[0] == 403, s)
    call(LOCKED, "POST", "/api/schedules", json.dumps({"id": "", "target_kind": "all", "schedule": "0 3 1 1 *", "name": 'x"} 1\nddd_backups_ok 1\n\\', "enabled": False}).encode(), **full)
    seen = call(LOCKED, "GET", "/metrics", **ro)
    check("a read-only token gets the metrics", seen[0] == 200 and b"\nddd_archives 1\n" in seen[1], seen)
    check("no secret is in them", not any(w in seen[1] for w in (b"topsecret", b"127.0.0.1", b"x.example", b"/backups", b"token")), seen)
    check("the name of a job cannot make up a metric", seen[1].count(b"\nddd_backups_ok ") == 1 and all(l.startswith(b"#") or l.count(b" ") >= 1 and l.rsplit(b" ", 1)[1].isdigit() for l in seen[1].strip().split(b"\n")), seen)
    for name in ("../../etc/passwd.tar.gz", "/etc/x.tar.gz", "x", "a\\u0000.tar.gz", ""):
        s = call(LOCKED, "POST", "/api/offsite/fetch", json.dumps({"archive_filename": name}).encode().replace(b"\\\\", b"\\"), **full)
        check(f"bringing back {name!r} is refused", s[0] == 400, s)
    check("read-only cannot bring anything back", (s := call(LOCKED, "POST", "/api/offsite/fetch", b'{"archive_filename":"web_1.tar.gz"}', **ro)[0]) == 403, s)
    sizes = "/api/mount-sizes?target=container:web&refresh=1"
    check("read-only cannot have folders measured", (s := call(LOCKED, "POST", sizes, b"", **ro)[0]) == 403, s)
    check("nor does a plain request, as any website can send", (s := call(OPEN, "GET", sizes)[0]) == 404, s)
    check("nor another website", (s := call(OPEN, "POST", sizes, b"", Origin="https://evil.example")[0]) == 403, s)
    check("read-only cannot download", (s := call(LOCKED, "GET", "/api/backups/web_1.tar.gz/download", **ro)[0]) == 403, s)
    for path in ("..%2F..%2Fetc%2Fpasswd", ".ddd%2Faudit.jsonl", ".ddd"):
        s = call(OPEN, "GET", f"/api/backups/{path}/download")[0]
        check(f"download of {path} is refused", s in (400, 404), s)

    check("read-only cannot unpack", (s := call(LOCKED, "POST", "/api/backups/web_1.tar.gz/unpack", b"", **ro)[0]) == 403, s)
    s = call(OPEN, "POST", "/api/backups/..%2F..%2Fetc%2Fx.tar/unpack", b"", Origin=f"http://127.0.0.1:{OPEN}")[0]
    check("unpacking something outside of the backup folder is refused", s in (400, 404), s)

    check("nor can another website unpack", (s := call(OPEN, "POST", "/api/backups/x.tar/unpack", b"", Origin="https://evil.example")[0]) == 403, s)

    # Files with several backups: all of it is taken, or nothing
    def several(listed, entries, cut=None):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as t:
            note = json.dumps({"ddd_set": 1, "archives": [{"filename": n, "size_bytes": s} for n, s in listed]}).encode()
            for i, d in [(tarfile.TarInfo("ddd_set.json"), note)] + entries:
                i.size = len(d)
                t.addfile(i, io.BytesIO(d))
        return buf.getvalue()[:cut]
    def entry(name, **pax):
        i = tarfile.TarInfo(name)
        i.pax_headers = pax
        return i
    box = "ddd-attack-open"
    here = lambda: docker("exec", box, "/ddd", "list").stdout
    was = here()
    two = [("set_2.tar.gz", 4), ("set_3~2.tar.gz", 4)]
    for what, data in {
        "a name that leads elsewhere": several([("../set_1.tar.gz", 4)], [(entry("../set_1.tar.gz"), b"evil")]),
        "another name in a pax header": several([("set_1.tar.gz", 4)], [(entry("set_1.tar.gz", path="../../etc/x.tar.gz"), b"evil")]),
        "the same backup twice": several([("set_1.tar.gz", 4)] * 2, [(entry("set_1.tar.gz"), b"evil")] * 2),
        "one that is not listed": several(two[:1], [(entry(n), b"evil") for n, _ in two]),
        "one that is missing": several(two, [(entry("set_2.tar.gz"), b"evil")]),
        "a link instead of a backup": several(two[:1], [(link("set_2.tar.gz", "/etc/passwd"), b"")]),
        "sizes that no file has": several([(n, 2**64 - 1) for n, _ in two], [(entry(n), b"evil") for n, _ in two]),
        "no end": several(two, [(entry(n), b"evil") for n, _ in two], 2600),
    }.items():
        s = upload(OPEN, "backups_x.tar", data)
        check(f"a file with several backups is refused: {what}", s == 400 and here() == was and alive(OPEN), (s, here()))
    check("a proper one is taken", (s := upload(OPEN, "backups_x.tar", several(two, [(entry(n), b"evil") for n, _ in two]))) == 200 and "set_3~2.tar.gz" in here(), s)
    for n, _ in two[::-1]:
        call(OPEN, "DELETE", f"/api/backups/{n}")

    # The same made-up sizes, in a file that was copied into the folder
    with tempfile.TemporaryDirectory() as d:
        with open(os.path.join(d, "backups_odd.tar"), "wb") as f:
            f.write(several([(n, 2**64 - 1) for n, _ in two], [(entry(n), b"evil") for n, _ in two]))
        r = docker("cp", os.path.join(d, "backups_odd.tar"), f"{box}:/backups/")
        s = call(OPEN, "GET", "/api/backups")
        check("made-up sizes in a copied file stop nothing", r.returncode == 0 and s[0] == 200 and b"backups_odd.tar" not in s[1] and alive(OPEN), (r.stderr, s))
        s = docker("exec", box, "/ddd", "unpack", "backups_odd.tar")
        check("nor does unpacking it", s.returncode == 1 and "damaged" in s.stderr and here() == was, s)
        call(OPEN, "DELETE", "/api/backups/backups_odd.tar")

    # Every route there is, so that a new one is looked at as well
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src", "server.blood"), encoding="utf-8") as f:
        source = f.read()
    routes = sorted(set(re.findall(r'req\.method == "([A-Z]+)" && req\.path == "([^"]+)"', source)))
    # Those with a name in them stand here by hand. This notices a new one.
    parts = set(re.findall(r'(?:req\.path|rest)\.(?:starts|ends)_with\("(/[^"]+)"\)', source))
    check("no route with a name in it is new", parts == {"/api/backups/", "/api/jobs/", "/api/schedules/", "/inspect", "/files", "/files/download", "/download", "/unpack", "/cancel", "/run"}, parts)
    routes += [("DELETE", "/api/backups/web_1.tar.gz"), ("DELETE", "/api/schedules/x"), ("POST", "/api/schedules/x/run"), ("POST", "/api/jobs/x/cancel"), ("GET", "/api/jobs/x"), ("GET", "/api/backups/web_1.tar.gz/inspect"),
               ("GET", "/api/backups/web_1.tar.gz/download"), ("GET", "/api/backups/web_1.tar.gz/files"), ("GET", "/api/backups/web_1.tar.gz/files/download"), ("POST", "/api/backups/web_1.tar.gz/unpack")]
    check("the routes were found", len(routes) > 40, routes)
    may, public = {"/mcp", "/api/restore/preflight", "/api/restore/stack/preflight"}, {"/", "/index.html", "/api/health", "/api/auth/status", "/api/auth/login", "/api/auth/logout", "/llms.txt"}
    for method, path in routes:
        body = None if method == "GET" else b"{}"
        if path not in public:
            check(f"{method} {path} needs a login", (s := call(LOCKED, method, path, body)[0]) == 401, s)
        if method != "GET" and path not in may | public:
            check(f"read-only may not {method} {path}", (s := call(LOCKED, method, path, body, **ro)[0]) == 403, s)
        if method == "GET" and path != "/api/events":  # which never ends
            check(f"read-only finds no secret in {path}", b"topsecret" not in (s := call(LOCKED, method, path, **ro))[1], s)
    tool = lambda name, who: call(LOCKED, "POST", "/mcp", json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": {"archive_filename": "web_1.tar.gz", "confirm": True}}}).encode(), **who)[1]
    tools = json.loads(call(LOCKED, "POST", "/mcp", b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}', **full)[1])["result"]["tools"]
    check("the tools were found", len(tools) >= 21, len(tools))
    for t in tools:
        said = tool(t["name"], ro)
        if t["description"].startswith("[Read-only]"):
            check(f"read-only finds no secret with {t['name']}", b"topsecret" not in said, said)
        else:
            check(f"read-only may not use {t['name']}", b"read-only" in said.lower() and (b"isError" in said or b'"error"' in said), said)
    check("the archive is still there", b"web_1.tar.gz" in call(LOCKED, "GET", "/api/backups", **ro)[1])

    # Single files of an archive
    files = "/api/backups/web_1.tar.gz/files"
    s = call(LOCKED, "GET", f"{files}?folder=data/volumes/v", **ro)
    check("read-only may see the names of files", s[0] == 200 and b'"name":"blob"' in s[1], s)
    s = call(LOCKED, "GET", f"{files}/download?path=data/volumes/v/blob", **full)
    check("a single file downloads", s[0] == 200 and len(s[1]) == 1000 and s[2].get("Content-Type") == "application/octet-stream", s)
    check("read-only cannot download one", (s := call(LOCKED, "GET", f"{files}/download?path=data/volumes/v/blob", **ro)[0]) == 403, s)
    check("read-only cannot put files back", (s := call(LOCKED, "POST", "/api/restore/files", b'{"archive_filename":"web_1.tar.gz","paths":["data/volumes/v/blob"]}', **ro)[0]) == 403, s)
    check("read-only cannot remove sandbox clone", (s := call(LOCKED, "POST", "/api/sandbox/remove", b'{"sandbox_id":"sb-1"}', **ro)[0]) == 403, s)
    check("unauthenticated cannot remove sandbox clone", (s := call(LOCKED, "POST", "/api/sandbox/remove", b'{"sandbox_id":"sb-1"}')[0]) == 401, s)
    check("foreign origin cannot remove sandbox clone", (s := call(OPEN, "POST", "/api/sandbox/remove", b'{"sandbox_id":"sb-1"}', Origin="https://evil.example")[0]) == 403, s)
    for bad_sid in ("", "bad id", '../x', 'sb"1', "a" * 81):
        s = call(LOCKED, "POST", "/api/sandbox/remove", json.dumps({"sandbox_id": bad_sid}).encode(), **full)
        check(f"bad sandbox_id {bad_sid!r} is refused", s[0] == 400 and b'"ok":false' in s[1], s)
    s = call(LOCKED, "POST", "/api/sandbox/remove", b'{"sandbox_id":"sb-does-not-exist"}', **full)
    check("unknown sandbox_id is refused without touching anything", s[0] == 400 and b'"ok":false' in s[1], s)
    for path in ("../../etc/passwd", "/etc/passwd", "data/volumes/v/../../../golden_record.json", "", "data/volumes/v/blo"):
        s = call(LOCKED, "GET", f"{files}/download?path={path}", **full)
        check(f"a file called {path!r} is not there", s[0] == 404, s)
    for service in ("../../x", "..", "a/b"):
        s = call(LOCKED, "GET", f"{files}?service={service}", **full)
        check(f"a service called {service!r} is refused", s[0] in (400, 404) and b'"ok":false' in s[1], s)
    for folder in ("/etc", "/", "relative", "/home/x/../../etc", "/var/run", "/srv/a:/etc"):
        s = call(LOCKED, "POST", "/api/restore/files?wait=true", json.dumps({"archive_filename": "web_1.tar.gz", "paths": ["data/volumes/v/blob"], "to_folder": folder}).encode(), **full)
        check(f"files are not put into {folder!r}", s[0] == 409 and b"Security error" in s[1], s)
    odd = tarfile.TarInfo('data/volumes/v/a"\r\nX-Evil: 1')
    upload(OPEN, "odd_1.tar.gz", archive([(odd, b"")]))
    s = call(OPEN, "GET", "/api/backups/odd_1.tar.gz/files/download?path=data/volumes/v/a%22%0D%0AX-Evil:%201")
    check("the name of a file adds no header", s[0] == 200 and "X-Evil" not in s[2], (s[0], dict(s[2])))
    call(OPEN, "DELETE", "/api/backups/odd_1.tar.gz")
    twice = tarfile.TarInfo("golden_record.json")
    for name, extra in {
        "a second Golden Record": [(twice, b"{}")],
        "a path that leaves the folder": [(tarfile.TarInfo("data/../../x"), b"x")],
    }.items():
        upload(OPEN, "bad.tar.gz", archive(extra))
        ans = call(OPEN, "GET", "/api/backups/bad.tar.gz/inspect")
        check(f"{name}: archive is refused", b'"ok":false' in ans[1][:400], ans)
        call(OPEN, "DELETE", "/api/backups/bad.tar.gz")
    for name, data in {
        "a header without an end": b"age-encryption.org/v1\n-> X25519 " + b"A" * 100_000,
        "a header with nothing in it": b"age-encryption.org/v1\n---\n",
        "a passphrase that would need 4 GiB": b"age-encryption.org/v1\n-> scrypt AAAAAAAAAAAAAAAAAAAAAA 22\n" + b"A" * 43 + b"\n--- " + b"A" * 43 + b"\n" + b"x" * 99,
        "one that is no number": b"age-encryption.org/v1\n-> scrypt AAAAAAAAAAAAAAAAAAAAAA 99999999999999999999\n" + b"A" * 43 + b"\n--- " + b"A" * 43 + b"\n" + b"x" * 99,
        "odd letters": "age-encryption.org/v1\n-> é é é\né\n--- é\n".encode() + b"\xff" * 99,
    }.items():
        upload(LOCKED, "bad_1.tar.gz.age", data, **full)
        ans = call(LOCKED, "GET", "/api/backups/bad_1.tar.gz.age/inspect", **full)
        check(f"encrypted, {name}: refused", b'"ok":false' in ans[1] and alive(LOCKED), ans)
        call(LOCKED, "DELETE", "/api/backups/bad_1.tar.gz.age", **full)
    upload(OPEN, "cut.tar.gz", good[:-30])
    check("a cut-off archive is refused", b'"ok":false' in call(OPEN, "GET", "/api/backups/cut.tar.gz/inspect")[1][:400])

    # A size that no file has, inside a stack archive
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t:
        i = tarfile.TarInfo("stack_manifest.json")
        i.size = 2
        t.addfile(i, io.BytesIO(b"{}"))
    i = tarfile.TarInfo("containers/web.tar.gz")
    i.pax_headers = {"size": str(2**64 - 100)}
    crafted = buf.getvalue()[:1024] + i.tobuf(tarfile.PAX_FORMAT) + bytes(1024)
    upload(LOCKED, "stack_odd_1.tar", crafted, **full)
    ans = call(LOCKED, "GET", "/api/backups/stack_odd_1.tar/files?service=web", **ro)
    check("a made-up size in an archive stops nothing", ans[0] in (400, 404, 409, 422) and alive(LOCKED), ans)

    # Clients that hold on to connections
    check("a large archive uploads", (s := upload(OPEN, "big_1.tar.gz", archive(big=40_000_000))) == 200, s)
    held = []
    for _ in range(14):
        c = socket.socket()
        c.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        c.connect(("127.0.0.1", OPEN))
        c.sendall(b"GET /api/backups/big_1.tar.gz/download HTTP/1.1\r\nHost: localhost\r\n\r\n")
        held.append(c)
    time.sleep(2)
    t = time.time()
    check("answers during 14 downloads nobody reads", alive(OPEN) and time.time() - t < 2, time.time() - t)
    s = call(OPEN, "GET", "/api/backups/big_1.tar.gz/download")[0]
    check("one more download is told to wait: 503", s == 503, s)
    for c in held:
        c.close()
    time.sleep(2)
    st, body, _ = call(OPEN, "GET", "/api/backups/big_1.tar.gz/download")
    check("downloads work again afterwards", st == 200 and len(body) > 40_000_000, (st, len(body)))
    held = []
    for _ in range(700):
        c = socket.create_connection(("127.0.0.1", OPEN), 5)
        c.sendall(b"GET / HTTP/1.1\r\nHo")
        held.append(c)
    t = time.time()
    check("answers with 700 half-sent requests open", alive(OPEN) and time.time() - t < 3, time.time() - t)
    for c in held:
        c.close()

    out, took = dripped.result()
    check("an upload that hardly moves is ended after a minute", b" 408 " in out[:40] and took < 80, (out[:200], took))

    # Last, because it locks the address out
    codes = [call(LOCKED, "POST", "/api/auth/login", b'{"password":"wrong"}')[0] for _ in range(12)]
    check("guessing passwords is stopped", codes[-1] == 429, codes)
    check("the right password does not help then", (s := call(LOCKED, "POST", "/api/auth/login", b'{"password":"right-password"}')[0]) == 429, s)


main()
