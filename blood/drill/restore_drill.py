#!/usr/bin/env python3
"""Real restore drill: back up a live stack on one Docker host, restore it on an empty one, check the data.

The hosts are throwaway Docker-in-Docker containers (`ddd-drill-*`); scenarios run side by side. Nothing on the real
Docker host is touched, and only the archive files travel from one to the other.

    python restore_drill.py up              # start the hosts, load images (once)
    python restore_drill.py run             # every scenario
    python restore_drill.py run sandbox     # only some
    python restore_drill.py down            # remove the hosts

Needs the images ddd:drill (docker build -t ddd:drill blood), docker:dind, alpine:3.19, postgres:15-alpine,
postgres:16-alpine, mariadb:10.11, mongo:7, lscr.io/linuxserver/mariadb, bitnamilegacy/postgresql:16, redis:7-alpine, influxdb:2-alpine and python:3.12-alpine on the real host.
Standard library only.
"""
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

HOSTS = {"src": 18081, "dst1": 18082, "dst2": 18083, "dst3": 18084, "dst4": 18085, "dst5": 18086}
if os.environ.get("DDD_DRILL_TARGETS"):  # fewer empty hosts, for a small computer
    HOSTS = dict(list(HOSTS.items())[:1 + int(os.environ["DDD_DRILL_TARGETS"])])
HERE = threading.local()  # the empty host this scenario works on, and what it has printed
IMAGES = ["ddd:drill", "alpine:3.19", "postgres:15-alpine", "mariadb:10.11"]
PG_PASSWORD = "p'a$s \"w"  # quotes, dollar and space on purpose
RESULTS = []

COMPOSE = r"""
name: shop
services:
  db:
    image: postgres:15-alpine
    environment: { POSTGRES_USER: shop, POSTGRES_DB: shop, POSTGRES_PASSWORD: "p'a$$s \"w" }
    volumes: [ "dbdata:/var/lib/postgresql/data" ]
    shm_size: 128m
    healthcheck: { test: ["CMD-SHELL", "pg_isready -U shop -h 127.0.0.1"], interval: 1s, timeout: 3s, retries: 60 }
  maria:
    image: mariadb:10.11
    environment: { MARIADB_ROOT_PASSWORD_FILE: /run/pw, MARIADB_DATABASE: crm }
    volumes: [ "mdata:/var/lib/mysql", "./maria-pw:/run/pw:ro" ]
  web:
    image: alpine:3.19
    hostname: webhost
    command: ["sh", "-c", "echo boot >> /data/boots; while true; do echo hello-$$GREETING | nc -l -p 80 >/dev/null; done"]
    environment: { GREETING: "a$$b", MULTI: "x=y=z" }
    labels: { drill.note: "costs $$5" }
    ports: [ "127.0.0.1:8088:80", "9099:80" ]
    volumes: [ "shared:/data", "./conf:/conf", "./app.conf:/etc/app.conf:ro", "/var/run/docker.sock:/var/run/docker.sock" ]
    read_only: true
    tmpfs: [ "/scratch:size=8m" ]
    mem_limit: 96m
    cap_add: [ NET_ADMIN ]
    security_opt: [ "no-new-privileges:true" ]
    extra_hosts: [ "legacy.internal:10.1.2.3" ]
    ulimits: { nofile: { soft: 2048, hard: 4096 } }
    sysctls: { net.core.somaxconn: "1024" }
    logging: { driver: json-file, options: { max-size: "1m" } }
    networks: { default: {}, edge: { aliases: [ shopfront ] } }
    depends_on: { db: { condition: service_healthy } }
    restart: unless-stopped
  reader:
    image: alpine:3.19
    command: ["sleep", "infinity"]
    init: true
    volumes: [ "shared:/data:ro" ]
    networks: [ default ]
    restart: "no"
  sidecar:
    image: alpine:3.19
    command: ["sleep", "infinity"]
    network_mode: "service:web"
    depends_on: [ web ]
networks: { edge: {} }
volumes: { dbdata: {}, mdata: {}, shared: {} }
"""


def real(host):
    """Scenarios say "dst"; each runs on a host of its own."""
    return HERE.host if host == "dst" else host


def say(*parts):
    text = " ".join(str(p) for p in parts)
    if getattr(HERE, "out", None) is None:
        print(text, flush=True)
    else:
        HERE.out.append(text)


def sh(*cmd, inp=None, check=True):
    p = subprocess.run(cmd, input=inp, capture_output=True)
    if check and p.returncode:
        raise RuntimeError(f"{' '.join(cmd)[:300]}\n{p.stdout.decode()}{p.stderr.decode()}")
    return p.stdout.decode(errors="replace").strip()


def on(host, *cmd, inp=None, check=True):
    return sh("docker", "exec", "-i", f"ddd-drill-{real(host)}", *cmd, inp=inp, check=check)


def docker(host, *args, **kw):
    return on(host, "docker", *args, **kw)


def api(host, method, path, body=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(f"http://127.0.0.1:{HOSTS[real(host)]}{path}", data=data, method=method)
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            out = r.read()
    except urllib.error.HTTPError as e:
        out = e.read()
    try:
        return json.loads(out)
    except ValueError:
        return out


def wait(what, fn, secs=60):
    end = time.time() + secs
    while time.time() < end:
        try:
            if fn():
                return
        except Exception:
            pass
        time.sleep(0.3)
    raise RuntimeError(f"timed out waiting for {what}")


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    say(("  ok    " if ok else "  FAIL  ") + name + ("" if ok else f"   <- {str(detail)[:600]}"))


def expect(name, got, want):
    check(name, got == want, f"got {got!r}, want {want!r}")


def parallel(*fns):
    errs = []

    def run(f):
        try:
            f()
        except Exception as e:  # reported below
            errs.append(e)

    ts = [threading.Thread(target=run, args=(f,)) for f in fns]
    [t.start() for t in ts]
    [t.join() for t in ts]
    if errs:
        raise errs[0]


# ---------------------------------------------------------------- hosts

def up_host(host):
    name = f"ddd-drill-{host}"
    if not sh("docker", "ps", "-q", "-f", f"name=^{name}$"):
        sh("docker", "rm", "-fv", name, check=False)
        sh("docker", "run", "-d", "--privileged", "--name", name, "-p", f"127.0.0.1:{HOSTS[host]}:8080",
           "docker:dind", "dockerd", "--host=unix:///var/run/docker.sock")
    wait(f"{host} dockerd", lambda: docker(host, "version"))
    for img in IMAGES:
        need(host, img)


PULL_LOCK = threading.Lock()


def need(host, img):
    """Bring an image from the real host, pulling it first if missing locally."""
    if img != "ddd:drill" and docker(host, "images", "-q", img):
        return
    if img != "ddd:drill":
        with PULL_LOCK:
            if not sh("docker", "images", "-q", img):
                sh("docker", "pull", "-q", img)
    save = subprocess.Popen(["docker", "save", img], stdout=subprocess.PIPE)
    subprocess.run(["docker", "exec", "-i", f"ddd-drill-{real(host)}", "docker", "load"], stdin=save.stdout, check=True, capture_output=True)
    save.wait()


def reset(host):
    """Back to an empty Docker host with only DDD on it."""
    ids = docker(host, "ps", "-aq").split()
    if ids:
        docker(host, "rm", "-fv", *ids)
    vols = docker(host, "volume", "ls", "-q").split()
    if vols:
        docker(host, "volume", "rm", "-f", *vols)
    docker(host, "network", "prune", "-f")
    on(host, "sh", "-c", "rm -rf /srv/shop /srv/restored /srv/moved /srv/nest /srv/pick")
    docker(host, "run", "-d", "--name", "ddd", "-p", "8080:8080", "-v", "/var/run/docker.sock:/var/run/docker.sock",
           "-v", "ddd_backups:/backups", "-e", "DDD_AUTH=off", "ddd:drill")
    wait(f"DDD on {host}", lambda: api(host, "GET", "/api/health").get("ok"))


# ---------------------------------------------------------------- the stack that gets backed up

def psql(host, name, sql, db="shop"):
    return docker(host, "exec", name, "psql", "-U", "shop", "-d", db, "-Atc", sql, check=False)


def maria(host, name, sql):
    return docker(host, "exec", name, "sh", "-c", f'mariadb -uroot -p"$(cat /run/pw)" -N -e "{sql}"', check=False)


def build_source():
    reset("src")
    on("src", "mkdir", "-p", "/srv/shop/conf")
    on("src", "sh", "-c", "cat > /srv/shop/docker-compose.yml", inp=COMPOSE.encode())
    on("src", "sh", "-c", "printf 'single=file\\n' > /srv/shop/app.conf; printf secret-m > /srv/shop/maria-pw; "
       "printf 'dir=file\\n' > /srv/shop/conf/site.ini")
    docker("src", "compose", "-f", "/srv/shop/docker-compose.yml", "up", "-d", "--wait")
    wait("mariadb", lambda: maria("src", "shop-maria-1", "select 1") == "1")
    # Written after start, so nothing but a real data restore can bring it back.
    psql("src", "shop-db-1", "create role app login password 'approle'; create table orders(id int primary key, note text); "
         "insert into orders select g, 'order '||g from generate_series(1,5000) g; grant select on orders to app;")
    psql("src", "shop-db-1", "create database second")
    psql("src", "shop-db-1", "create table t(v text); insert into t values ('second-db')", db="second")
    maria("src", "shop-maria-1", "create table crm.people(n varchar(20)); insert into crm.people values ('Ada'); "
          "create user app@'%' identified by 'x'; grant select on crm.* to app@'%'")
    docker("src", "exec", "shop-web-1", "sh", "-c",
           "mkdir -p /data/d && echo unique-7731 > /data/d/file && ln -s /etc/hostname /data/abs && ln -s ../../x /data/d/up "
           "&& chown 1234:2345 /data/d/file && chmod 640 /data/d/file && touch -d '2001-02-03 04:05:06' /data/d/file "
           "&& echo spaced > '/data/trailing ' && echo back > '/data/a\\b'")


def check_app(host, web, reader=None):
    q = lambda *a: docker(host, "exec", web, *a, check=False)
    expect("file written after start", q("cat", "/data/d/file"), "unique-7731")
    expect("owner, mode and time", q("stat", "-c", "%u:%g %a %Y", "/data/d/file"), "1234:2345 640 981173106")
    expect("absolute symlink", q("readlink", "/data/abs"), "/etc/hostname")
    expect("escaping symlink", q("readlink", "/data/d/up"), "../../x")
    expect("odd file names", q("cat", "/data/trailing ", "/data/a\\b"), "spaced\nback")
    expect("bind folder", q("cat", "/conf/site.ini"), "dir=file")
    expect("bind single file", q("cat", "/etc/app.conf"), "single=file")
    expect("dollar in environment", q("sh", "-c", 'echo "$GREETING $MULTI"'), "a$b x=y=z")
    if reader:
        expect("shared volume is still shared", docker(host, "exec", reader, "cat", "/data/d/file", check=False), "unique-7731")
        n = q("sh", "-c", "wc -l < /data/boots")
        expect("shared volume is the same one", docker(host, "exec", reader, "sh", "-c", "wc -l < /data/boots", check=False), n)


def check_config(host, web, in_place, stack_net=None):
    c = json.loads(docker(host, "inspect", web))[0]
    h = c["HostConfig"]
    ports = sorted((b["HostIp"], b["HostPort"]) for bs in (h["PortBindings"] or {}).values() for b in bs or [])
    expect("ports", sorted(p for _, p in ports), ["8088", "9099"] if in_place else [])
    if in_place:
        check("loopback-only port stays loopback-only", ("127.0.0.1", "8088") in ports, ports)
        expect("restart policy", h["RestartPolicy"]["Name"], "unless-stopped")
        expect("hostname", c["Config"]["Hostname"], "webhost")
        expect("label with a dollar", c["Config"]["Labels"].get("drill.note"), "costs $5")
    expect("read-only root", h["ReadonlyRootfs"], True)
    expect("memory limit", h["Memory"], 96 * 1024 * 1024)
    expect("tmpfs", h["Tmpfs"], {"/scratch": "size=8m"})
    check("security_opt", any("no-new-privileges" in s for s in h["SecurityOpt"] or []), h["SecurityOpt"])
    expect("extra_hosts", h["ExtraHosts"], ["legacy.internal:10.1.2.3"])
    check("ulimits", any(u["Name"] == "nofile" and u["Soft"] == 2048 for u in h["Ulimits"] or []), h["Ulimits"])
    expect("sysctls", h["Sysctls"], {"net.core.somaxconn": "1024"})
    expect("log options", h["LogConfig"]["Config"].get("max-size"), "1m")
    check("capability", any("NET_ADMIN" in x for x in h["CapAdd"] or []), h["CapAdd"])
    sock = any(m["Destination"] == "/var/run/docker.sock" for m in c["Mounts"])
    expect("docker.sock only in place", sock, in_place)
    return c


def check_pg(host, name):
    try:
        wait(name, lambda: psql(host, name, "select 1") == "1", 40)
    except RuntimeError:
        check("postgres is up", False, docker(host, "logs", "--tail", "15", name, check=False))
        return
    expect("postgres rows", psql(host, name, "select count(*), max(note) from orders"), "5000|order 999")
    expect("postgres role", psql(host, name, "select count(*) from pg_roles where rolname='app'"), "1")
    expect("postgres second database", psql(host, name, "select v from t", db="second"), "second-db")


def check_maria(host, name):
    try:
        wait(name, lambda: maria(host, name, "select 1") == "1", 60)
    except RuntimeError:
        check("mariadb is up", False, docker(host, "logs", "--tail", "15", name, check=False))
        return
    expect("mariadb row", maria(host, name, "select n from crm.people"), "Ada")
    expect("mariadb user", maria(host, name, "select count(*) from mysql.user where user='app'"), "1")


def transfer(archive):
    data = api("src", "GET", f"/api/backups/{archive}/download")
    if not isinstance(data, bytes):
        raise RuntimeError(f"download failed: {data}")
    up = api("dst", "POST", f"/api/backups/upload?filename={archive}", raw=data)
    if not up.get("ok"):
        raise RuntimeError(f"upload failed: {up}")


ARCHIVES = {}


def backup():
    print("== backup")
    build_source()
    names = [f"shop-{s}-1" for s in ("db", "maria", "web", "reader", "sidecar")]
    r = api("src", "POST", "/api/backup/stack?sync=1", {"stack": "shop", "containers": names})
    check("stack backup is complete", r.get("ok") and r.get("status") == "complete", json.dumps(r)[:1500])
    say("        notes:", r.get("warnings"), r.get("total_wall_ms"), "ms")
    ARCHIVES["stack"] = r["archive_name"]
    p = api("src", "POST", "/api/backup/container?sync=1", {"container": "shop-db-1", "quiesce": "pause"})
    check("single backup with pause", p.get("ok") and p.get("verified"), p)
    ARCHIVES["paused"] = p["archive_name"]
    p = api("src", "POST", "/api/backup/container?sync=1", {"container": "shop-db-1"})
    ARCHIVES["single"] = p["archive_name"]
    p = api("src", "POST", "/api/backup/container?sync=1", {"container": "shop-web-1"})
    ARCHIVES["web"] = p["archive_name"]
    p = api("src", "POST", "/api/backup/container?sync=1", {"container": "shop-db-1", "include_secrets": False})
    ARCHIVES["redacted"] = p["archive_name"]
    expect("nothing left paused", docker("src", "ps", "-q", "-f", "status=paused"), "")
    left = [f for f in docker("src", "run", "--rm", "-v", "ddd_backups:/b", "alpine:3.19", "ls", "-A", "/b").split("\n")
            if f not in (".ddd", ".ddd-mount-ok") and f not in ARCHIVES.values()]
    expect("no leftovers in the backup folder", left, [])


def show(r):
    if not r.get("ok"):
        say("        error:", r.get("error"))
        for l in r.get("logs", [])[-25:]:
            say("        |", l)


def check_sidecar(host, sidecar, web):
    c = json.loads(docker(host, "inspect", sidecar))[0]
    web_id = json.loads(docker(host, "inspect", web))[0]["Id"]
    expect("sidecar shares the web container's network", c["HostConfig"]["NetworkMode"].replace(web, web_id), f"container:{web_id}")
    expect("sidecar runs", c["State"]["Status"], "running")


def host_file(path, host="dst"):
    return on(host, "cat", path, check=False)


def scenario_direct():
    pf = api("dst", "POST", "/api/restore/stack/preflight", {"archive_filename": ARCHIVES["stack"]})
    g = pf.get("guide") or {}
    expect("the guide sees another computer", g.get("same_host"), "no")
    folders = {f["host"]: f for f in g.get("folders", [])}
    expect("the guide lists every host path once", sorted(folders), ["/srv/shop/app.conf", "/srv/shop/conf", "/srv/shop/maria-pw"])
    expect("they do not exist here yet", {f["state"] for f in folders.values()}, {"missing"})
    expect("images are here", {i["state"] for i in g.get("images", [])}, {"here"})
    r = api("dst", "POST", "/api/restore/stack/execute?sync=1", {"archive_filename": ARCHIVES["stack"], "mode": "direct"})
    check("in-place stack restore", r.get("ok"), r.get("error"))
    show(r)
    check_app("dst", "shop-web-1", "shop-reader-1")
    c = check_config("dst", "shop-web-1", True)
    check("second network and alias", "shopfront" in (c["NetworkSettings"]["Networks"].get("shop_edge") or {}).get("Aliases") or [],
          list(c["NetworkSettings"]["Networks"]))
    check_pg("dst", "shop-db-1")
    check_maria("dst", "shop-maria-1")
    expect("services find each other", docker("dst", "exec", "shop-reader-1", "sh", "-c", "getent hosts db >/dev/null && echo yes", check=False), "yes")
    check_sidecar("dst", "shop-sidecar-1", "shop-web-1")
    expect("compose sees its stack", docker("dst", "compose", "ls", "-q"), "shop")
    expect("host folder is back at its path", host_file("/srv/shop/conf/site.ini"), "dir=file")
    expect("host file is back at its path", host_file("/srv/shop/app.conf"), "single=file")
    expect("compose file is back", host_file("/srv/shop/docker-compose.yml"), COMPOSE.strip())
    binds = {m["Destination"]: m.get("Source") for m in c["Mounts"] if m["Type"] == "bind"}
    expect("the container uses the host folder again", binds.get("/conf"), "/srv/shop/conf")
    p = subprocess.run(["docker", "exec", f"ddd-drill-{real('dst')}", "docker", "compose", "-f", "/srv/shop/docker-compose.yml", "up", "-d", "--dry-run"], capture_output=True, text=True)
    check("the original compose file still works there", p.returncode == 0, p.stderr[-600:])


def scenario_sandbox():
    t0 = time.time()
    j = api("dst", "POST", "/api/restore/stack/execute", {"archive_filename": ARCHIVES["stack"], "mode": "sandbox"})
    check("a stack restore answers at once", j.get("job_id") and time.time() - t0 < 5, j)
    seen, job = [], {}
    while job.get("status") not in ("done", "failed"):
        job = api("dst", "GET", f"/api/jobs/{j['job_id']}")["job"]
        if job["status"] == "running" and (job["progress_pct"], job["stage"]) not in seen:
            seen.append((job["progress_pct"], job["stage"]))
        time.sleep(0.1)
    check("and says which service it is at", any("of 5: shop-db-1-restored" in s for _, s in seen) and seen == sorted(seen), seen)
    refused = api("dst", "POST", f"/api/jobs/{j['job_id']}/cancel")
    check("a restore cannot be cancelled", not refused.get("ok") and "restore" in refused.get("error", ""), refused)
    r = json.loads(job["result_json"])
    check("stack clone", r.get("ok"), r.get("error"))
    show(r)
    check_app("dst", "shop-web-1-restored", "shop-reader-1-restored")
    check_config("dst", "shop-web-1-restored", False)
    check_pg("dst", "shop-db-1-restored")
    check_maria("dst", "shop-maria-1-restored")
    check_sidecar("dst", "shop-sidecar-1-restored", "shop-web-1-restored")


def compose_up(r, project_dir):
    on("dst", "mkdir", "-p", project_dir)
    on("dst", "sh", "-c", f"cat > {project_dir}/docker-compose.yml", inp=r["compose_yml"].encode())
    on("dst", "sh", "-c", f"cat > {project_dir}/.env", inp=r["env_file"].encode())
    p = subprocess.run(["docker", "exec", f"ddd-drill-{real('dst')}", "docker", "compose", "-f", f"{project_dir}/docker-compose.yml", "up", "-d"],
                       capture_output=True, text=True)
    check("generated compose file starts", p.returncode == 0, p.stderr[-900:] + "\n" + r["compose_yml"])
    return p.returncode == 0


def scenario_compose():
    r = api("dst", "POST", "/api/restore/stack/execute?sync=1", {"archive_filename": ARCHIVES["stack"], "mode": "compose"})
    check("stack data restored for compose", r.get("ok"), r.get("error"))
    show(r)
    if compose_up(r, "/srv/restored"):
        name = lambda s: docker("dst", "ps", "-a", "--format", "{{.Names}}", "-f", f"label=com.docker.compose.service={s}")
        check_app("dst", name("web"), name("reader"))
        check_config("dst", name("web"), True)
        check_pg("dst", name("db"))
        check_maria("dst", name("maria"))
        check_sidecar("dst", name("sidecar"), name("web"))


def scenario_single():
    for kind in ("single", "paused"):
        reset("dst")
        transfer(ARCHIVES[kind])
        r = api("dst", "POST", "/api/restore/execute?sync=1", {"archive_filename": ARCHIVES[kind], "mode": "direct"})
        check(f"in-place restore of one container ({kind})", r.get("ok"), r.get("error"))
        show(r)
        say("        database:", r.get("db_imported"), r.get("db_import_message"))
        expect("database came from the right copy", r.get("db_imported"), kind == "single")
        check_pg("dst", "shop-db-1")


def scenario_single_compose():
    r = api("dst", "POST", "/api/restore/execute?sync=1", {"archive_filename": ARCHIVES["web"], "mode": "compose"})
    check("one container restored for compose", r.get("ok"), r.get("error"))
    show(r)
    if compose_up(r, "/srv/restored"):
        web = docker("dst", "ps", "-a", "--format", "{{.Names}}", "-f", "label=com.docker.compose.project=restored")
        check_app("dst", web)
        check_config("dst", web, True)


def scenario_again():
    """A second in-place restore over changed data must bring the old state back, not a mix."""
    args = {"archive_filename": ARCHIVES["web"], "mode": "direct"}
    check("first restore", api("dst", "POST", "/api/restore/execute?sync=1", args).get("ok"))
    docker("dst", "exec", "shop-web-1", "sh", "-c", "echo changed > /data/d/file; echo new > /data/added-later", check=False)
    docker("dst", "rm", "-f", "shop-web-1")
    on("dst", "sh", "-c", "echo changed > /srv/shop/conf/site.ini; echo x > /srv/shop/conf/added-later; echo mine > /srv/shop/docker-compose.yml")
    r = api("dst", "POST", "/api/restore/execute?sync=1", args)
    check("folders with files are not replaced unasked", not r.get("ok") and "/srv/shop/conf" in r.get("error", ""), r)
    expect("and nothing was changed", host_file("/srv/shop/conf/site.ini"), "changed")
    r = api("dst", "POST", "/api/restore/execute?sync=1", {**args, "replace_folders": True})
    check("second restore", r.get("ok"), r.get("error"))
    show(r)
    check_app("dst", "shop-web-1")
    expect("newer files are gone", docker("dst", "exec", "shop-web-1", "sh", "-c", "ls -A /data | grep -c -e added -e ddd-previous", check=False), "0")
    expect("newer files are gone from the host folder", on("dst", "ls", "-A", "/srv/shop/conf"), "site.ini")
    expect("a compose file that is there stays", host_file("/srv/shop/docker-compose.yml"), "mine")


def scenario_moved():
    """To other folders, chosen by the original path."""
    args = {"archive_filename": ARCHIVES["web"], "mode": "direct"}
    ov = [{"source_path": "/srv/shop/conf", "target_host_path": "/srv/moved/conf"}, {"source_path": "/srv/shop/app.conf", "target_host_path": "volume"}]
    on("dst", "mkdir", "-p", "/srv/moved/conf")
    docker("dst", "run", "-d", "--name", "user", "-v", "/srv/moved/conf:/c", "alpine:3.19", "sleep", "infinity")
    r = api("dst", "POST", "/api/restore/execute?sync=1", {**args, "bind_path_overrides": ov, "replace_folders": True})
    check("a folder in use is refused", not r.get("ok") and "'user'" in r.get("error", ""), r.get("error"))
    docker("dst", "rm", "-f", "user")
    for bad in ("/etc/x", "/srv/../etc", "/"):
        r = api("dst", "POST", "/api/restore/execute?sync=1", {**args, "replace_folders": True, "bind_path_overrides": [{"source_path": "/srv/shop/conf", "target_host_path": bad}]})
        check(f"{bad} is refused", not r.get("ok") and "Security" in r.get("error", ""), r.get("error"))
    r = api("dst", "POST", "/api/restore/execute?sync=1", {**args, "folders": "original", "target_name": "copy"})
    check("a copy cannot take the original folders", not r.get("ok") and "copy" in r.get("error", ""), r.get("error"))
    r = api("dst", "POST", "/api/restore/execute?sync=1", {**args, "bind_path_overrides": ov})
    check("restore into other folders", r.get("ok"), r.get("error"))
    show(r)
    check_app("dst", "shop-web-1")
    expect("the folder is where it was sent", host_file("/srv/moved/conf/site.ini"), "dir=file")
    kinds = {m["Destination"]: m["Type"] for m in json.loads(docker("dst", "inspect", "shop-web-1"))[0]["Mounts"]}
    expect("and the file is in a volume", (kinds.get("/conf"), kinds.get("/etc/app.conf")), ("bind", "volume"))


MOVED = r"""
name: shed
services:
  db:
    image: postgres:15-alpine
    environment: { POSTGRES_PASSWORD: pw }
    volumes: [ "./db:/var/lib/postgresql/data" ]
    healthcheck: { test: ["CMD-SHELL", "pg_isready -U postgres -h 127.0.0.1"], interval: 1s, timeout: 3s, retries: 60 }
  web:
    image: alpine:3.19
    command: ["sleep", "infinity"]
    volumes:
      - ./conf:/conf
      - ${ROOT}/data:/data
      - /srv/beside/in:/in
"""


def scenario_app_folder():
    """An app moves to another folder as a whole, with its compose files."""
    reset("dst")
    on("dst", "sh", "-c", "rm -rf /srv/shed /srv/beside /srv/new; mkdir -p /srv/shed/conf /srv/shed/data/sub /srv/beside/in; echo c > /srv/shed/conf/c; "
       "echo d > /srv/shed/data/sub/d; echo i > /srv/beside/in/i; echo ROOT=/srv/shed > /srv/shed/.env; cat > /srv/shed/compose.yml", inp=MOVED.encode())
    docker("dst", "compose", "-f", "/srv/shed/compose.yml", "up", "-d", "--wait")
    docker("dst", "exec", "shed-db-1", "psql", "-U", "postgres", "-c", "create table t as select 7 as v")
    a = api("dst", "POST", "/api/backup/stack?sync=1", {"stack": "shed", "containers": ["shed-db-1", "shed-web-1"]})["archive_name"]
    docker("dst", "rm", "-f", "shed-db-1", "shed-web-1")
    on("dst", "mv", "/srv/shed", "/srv/old")
    g = api("dst", "POST", "/api/restore/stack/preflight", {"archive_filename": a})["guide"]
    expect("the guide knows the folder of the app", (g["app_folder"], g["app_suggested"], g["app_lost"], g["app_state"]), ("/srv/shed", "/srv/shed", False, "missing"))
    expect("and which folders are in it", {f["source"]: f["in_app"] for f in g["folders"]}, {"/srv/shed/db": True, "/srv/shed/conf": True, "/srv/shed/data": True, "/srv/beside/in": False})
    run = lambda **b: api("dst", "POST", "/api/restore/stack/execute?sync=1", {"archive_filename": a, "mode": "direct", "replace_folders": True, **b})
    for bad in ("C:\\Docker\\shed", "/etc/shed", "/var/lib/docker/x", "shed", "/srv/../etc"):
        r = run(app_folder=bad)
        check(f"the app does not go to {bad}", not r.get("ok") and not docker("dst", "ps", "-aq", "-f", "name=shed-"), r)
    r = run(app_folder="/srv/x", mode="sandbox", target_suffix="-copy")
    check("a copy does not take a folder for the app", not r.get("ok") and "app_folder" in r.get("error", ""), r.get("error"))
    r = run(app_folder="/srv/new/shed")
    check("the app is restored into another folder", r.get("ok"), r.get("error"))
    expect("with its compose file, .env and folders", on("dst", "sh", "-c", "cd /srv/new/shed && ls -A && cat conf/c data/sub/d"), ".env\ncompose.yml\nconf\ndata\ndb\nc\nd")
    expect("nothing is at the old place", on("dst", "sh", "-c", "ls /srv/shed 2>/dev/null", check=False), "")
    expect("the database has its rows", docker("dst", "exec", "shed-db-1", "psql", "-U", "postgres", "-Atc", "select v from t"), "7")
    said = [w for w in r["warnings"] if "old folder" in w]
    check("a line with the old folder is named once", len(said) == 1 and ".env, line 1" in said[0], r["warnings"])
    on("dst", "sh", "-c", "echo ROOT=/srv/new/shed > /srv/new/shed/.env")
    ids = docker("dst", "ps", "-q", "--no-trunc", "-f", "name=shed-")
    docker("dst", "compose", "-f", "/srv/new/shed/compose.yml", "up", "-d", "--wait")
    expect("Compose goes on from the new folder", docker("dst", "exec", "shed-db-1", "psql", "-U", "postgres", "-Atc", "select v from t"), "7")
    check("and knew the containers", bool(ids) and "/srv/new/shed/compose.yml" in docker("dst", "compose", "ls", "-a"))
    again = api("dst", "POST", "/api/backup/stack?sync=1", {"stack": "shed", "containers": ["shed-web-1"]})["archive_name"]
    expect("the next backup is from the new folder", api("dst", "POST", "/api/restore/stack/preflight", {"archive_filename": again})["guide"]["app_folder"], "/srv/new/shed")


def scenario_left_out():
    """What a backup left out is nowhere else, so a restore must not delete it."""
    reset("dst")
    seed = lambda: on("dst", "sh", "-c", "rm -rf /srv/arr /mnt/media; mkdir -p /srv/arr/config /srv/arr/data/films /srv/arr/data/torrents /mnt/media/tv; echo c > /srv/arr/config/c; "
                      "echo f > /srv/arr/data/films/film; echo t > /srv/arr/data/torrents/t; echo tv > /mnt/media/tv/show")
    files = lambda d: on("dst", "sh", "-c", f"cd {d} 2>/dev/null && find . -type f | sort | tr '\\n' ' '", check=False).strip()
    app = lambda name, *a: docker("dst", "run", "-d", "--init", "--name", name, *a, "alpine:3.19", "sleep", "infinity")
    gone = lambda name: docker("dst", "rm", "-f", name)

    # A folder and a volume that are not ticked, as films on a NAS
    seed()
    app("son", "-v", "/srv/arr/config:/config", "-v", "/mnt/media/tv:/tv", "-v", "cache:/cache")
    docker("dst", "exec", "son", "sh", "-c", "echo x > /cache/keep")
    a = back_up("son", scope="custom", selected_binds=["/config"], include_volumes=False)["archive_name"]
    gone("son")
    restore(a, replace_folders=True)
    expect("a folder and a volume that are not in the backup are used as they are", (files("/mnt/media"), docker("dst", "exec", "son", "ls", "/cache")), ("./tv/show", "keep"))
    gone("son")
    docker("dst", "volume", "rm", "cache")
    on("dst", "rm", "-rf", "/srv/arr", "/mnt/media")
    g = api("dst", "POST", "/api/restore/preflight", {"archive_filename": a})["guide"]
    expect("on another computer the guide says what is not in the backup", ([(v["name"], v["here"]) for v in g["not_saved"]], [(f["source"], f["state"]) for f in g["folders"] if not f["archived"]]), ([("cache", False)], [("/mnt/media/tv", "missing")]))
    restore(a)
    expect("and the settings are back there", files("/srv/arr"), "./config/c")
    gone("son")

    # A folder inside a ticked one is not ticked
    seed()
    app("rad", "-v", "/srv/arr/data:/data", "-v", "/srv/arr/data/films:/data/films")
    a = back_up("rad", scope="custom", selected_binds=["/data"])["archive_name"]
    listed = docker("dst", "exec", "ddd", "/ddd", "list", a, "data/binds/data", "--json")
    check("it does not come in through the folder above it", "torrents" in listed and "film\"" not in docker("dst", "exec", "ddd", "/ddd", "list", a, "data/binds/data/films", "--json", check=False), listed)
    gone("rad")
    on("dst", "sh", "-c", "echo new > /srv/arr/data/films/newer; echo changed > /srv/arr/data/torrents/t; echo junk > /srv/arr/data/junk")
    restore(a, replace_folders=True)
    expect("and a restore leaves it alone, and replaces the rest", (files("/srv/arr/data"), host_file("/srv/arr/data/torrents/t")), ("./films/film ./films/newer ./torrents/t", "t"))
    gone("rad")

    # Left out by a pattern, in a host folder and in a volume
    seed()
    app("one", "-v", "/srv/arr/data:/data", "-v", "box:/box")
    docker("dst", "exec", "one", "sh", "-c", "mkdir -p /box/cache /box/deep/er; echo 1 > /box/cache/x; echo 1 > /box/deep/er/a.log; echo 1 > /box/keep; chown 33:44 /data/films /box/deep")
    a = back_up("one", leave_out=["/data/films", "cache/", "*.log"])["archive_name"]
    docker("dst", "exec", "one", "sh", "-c", "rm /data/torrents/t; echo later > /data/films/later; rm /box/keep; echo junk > /box/junk")
    gone("one")
    restore(a, replace_folders=True)
    expect("what a pattern left out stays", files("/srv/arr/data"), "./films/film ./films/later ./torrents/t")
    expect("in a volume too", docker("dst", "exec", "one", "sh", "-c", "cd /box; find . -type f | sort | tr '\\n' ' '; stat -c %u:%g /data/films deep | xargs"), "./cache/x ./deep/er/a.log ./keep 33:44 33:44")
    check("and nothing of the restore is left", ".ddd" not in on("dst", "ls", "-A", "/srv/arr/data") + docker("dst", "exec", "one", "ls", "-A", "/box"))

    # Two services: one replaces a folder in which the other has one that is not in the backup.
    gone("one")
    seed()
    app("t-son", "-v", "/srv/arr/data/films:/films")
    app("t-qb", "-v", "/srv/arr/data:/data")
    api("dst", "POST", "/api/container-settings", {"target": "container:t-son", "exclude": ["/films"]})
    r = api("dst", "POST", "/api/backup/stack?sync=1", {"stack": "t", "containers": ["t-son", "t-qb"]})
    gone("t-son"), gone("t-qb")
    on("dst", "sh", "-c", "echo newer > /srv/arr/data/films/film; echo later > /srv/arr/data/films/later")
    r = api("dst", "POST", "/api/restore/stack/execute?sync=1", {"archive_filename": r["archive_name"], "mode": "direct", "replace_folders": True})
    check("a stack restores", r.get("ok"), r.get("error"))
    expect("and one service does not replace what the other uses as it is", (host_file("/srv/arr/data/films/film"), files("/srv/arr/data/films")), ("newer", "./film ./later"))

    # Folders in folders: two are in the backup, and the two inside them are not. The one above is restored first.
    gone("t-son"), gone("t-qb")
    on("dst", "sh", "-c", "rm -rf /srv/arr; mkdir -p /srv/arr/data/sub/media/tv; echo old > /srv/arr/data/top; echo old > /srv/arr/data/sub/s; echo old > /srv/arr/data/sub/media/film; echo old > /srv/arr/data/sub/media/tv/show")
    app("n-1top", "-v", "/srv/arr/data:/data")
    app("n-2sub", "-v", "/srv/arr/data/sub:/sub")
    app("n-3tv", "-v", "/srv/arr/data/sub/media/tv:/tv")
    app("n-4media", "-v", "/srv/arr/data/sub/media:/media")
    for name, path in (("n-3tv", "/tv"), ("n-4media", "/media")):
        api("dst", "POST", "/api/container-settings", {"target": "container:" + name, "exclude": [path]})
    names = ["n-1top", "n-2sub", "n-3tv", "n-4media"]
    a = api("dst", "POST", "/api/backup/stack?sync=1", {"stack": "n", "containers": names})["archive_name"]
    for how in ("undo", "keep"):
        for name in names:
            docker("dst", "rm", "-f", name, check=False)
        on("dst", "sh", "-c", "cd /srv/arr/data; echo changed > top; echo changed > sub/s; echo live > sub/media/film; echo live > sub/media/tv/show; echo live > sub/media/tv/later")
        r = api("dst", "POST", "/api/restore/stack/execute?sync=1", {"archive_filename": a, "mode": "direct", "replace_folders": True, "if_one_fails": how})
        expect(f"folders in folders: what is not in the backup is left alone ({how})", (r.get("ok"), r.get("error"), on("dst", "sh", "-c", "cd /srv/arr/data; find . -type f | sort | xargs grep .").split()),
               (True, "", ["./sub/media/film:live", "./sub/media/tv/later:live", "./sub/media/tv/show:live", "./sub/s:old", "./top:old"]))

    # The folder inside comes first, and what is not in the backup is beside it.
    for name in names:
        docker("dst", "rm", "-f", name, check=False)
    tree = lambda: on("dst", "sh", "-c", "cd /srv/arr/data; find . -type f | sort | xargs grep .").split()
    on("dst", "sh", "-c", "rm -rf /srv/arr; mkdir -p /srv/arr/data/sub /srv/arr/data/films; cd /srv/arr/data; echo old > top; echo old > sub/s; echo old > films/film")
    app("k-films", "-v", "/srv/arr/data/films:/films")
    app("k-sub", "-v", "/srv/arr/data/sub:/sub")
    app("k-top", "--label", "com.docker.compose.depends_on=k-sub:service_started:false", "-v", "/srv/arr/data:/data")
    api("dst", "POST", "/api/container-settings", {"target": "container:k-films", "exclude": ["/films"]})
    names = ["k-films", "k-sub", "k-top"]
    a = api("dst", "POST", "/api/backup/stack?sync=1", {"stack": "k", "containers": names})["archive_name"]
    for how in ("undo", "keep"):
        for name in names:
            docker("dst", "rm", "-f", name, check=False)
        on("dst", "sh", "-c", "cd /srv/arr/data; echo changed > top; echo changed > sub/s; echo live > films/film")
        r = api("dst", "POST", "/api/restore/stack/execute?sync=1", {"archive_filename": a, "mode": "direct", "replace_folders": True, "if_one_fails": how})
        expect(f"also when the folder beside it was restored first ({how})", (r.get("ok"), r.get("error"), tree()), (True, "", ["./films/film:live", "./sub/s:old", "./top:old"]))
    for name in names:
        docker("dst", "rm", "-f", name, check=False)

    # A service leaves out by a pattern what the one above it has in its backup.
    on("dst", "sh", "-c", "rm -rf /srv/arr; mkdir -p /srv/arr/data/sub/media /srv/arr/data/sub/cache; cd /srv/arr/data; echo old > top; echo old > sub/s; echo old > sub/cache/c; echo old > sub/media/film; echo old > sub/media/deleted")
    app("p-1top", "-v", "/srv/arr/data:/data")
    app("p-2sub", "-v", "/srv/arr/data/sub:/sub")
    app("p-3media", "-v", "/srv/arr/data/sub/media:/media")
    api("dst", "POST", "/api/container-settings", {"target": "container:p-2sub", "leave_out": ["media/", "cache/"]})
    api("dst", "POST", "/api/container-settings", {"target": "container:p-3media", "exclude": ["/media"]})
    names = ["p-1top", "p-2sub", "p-3media"]
    a = api("dst", "POST", "/api/backup/stack?sync=1", {"stack": "p", "containers": names})["archive_name"]
    for how in ("undo", "keep"):
        for name in names:
            docker("dst", "rm", "-f", name, check=False)
        on("dst", "sh", "-c", "cd /srv/arr/data; echo changed > sub/s; rm -f sub/media/deleted; echo live > sub/media/film")
        r = api("dst", "POST", "/api/restore/stack/execute?sync=1", {"archive_filename": a, "mode": "direct", "replace_folders": True, "if_one_fails": how})
        expect(f"nothing old comes into a folder that is left alone ({how})", (r.get("ok"), r.get("error"), tree()), (True, "", ["./sub/cache/c:old", "./sub/media/film:live", "./sub/s:old", "./top:old"]))
    for name in names:
        docker("dst", "rm", "-f", name, check=False)

    # One container with a folder and one inside it
    for i, inner in enumerate(("/sub", "/a-sub")):
        on("dst", "sh", "-c", "rm -rf /srv/arr; mkdir -p /srv/arr/data/sub/films; cd /srv/arr/data; echo old > top; echo old > sub/s; echo old > sub/films/film")
        app("both", "-v", "/srv/arr/data:/data", "-v", f"/srv/arr/data/sub:{inner}", "-v", "/srv/arr/data/sub/films:/films")
        a = back_up("both", scope="custom", selected_binds=["/data", inner])["archive_name"]
        gone("both")
        on("dst", "sh", "-c", "cd /srv/arr/data; echo changed > top; echo changed > sub/s; echo live > sub/films/film; echo live > sub/films/later")
        restore(a, replace_folders=True)
        expect(f"one container with both of them ({i + 1})", tree(), ["./sub/films/film:live", "./sub/films/later:live", "./sub/s:old", "./top:old"])
        gone("both")


def scenario_inside():
    """Folders and files inside a folder that is replaced as well, and patterns that are meant for the inner one."""
    reset("dst")
    tree = lambda: on("dst", "sh", "-c", "cd /srv/arr/data; find . -type f | sort | xargs grep .").split()
    seed = lambda text: on("dst", "sh", "-c", "rm -rf /srv/arr; mkdir -p /srv/arr/data; cd /srv/arr/data; " + text)
    app = lambda name, *a: docker("dst", "run", "-d", "--init", "--name", name, *a, "alpine:3.19", "sleep", "infinity")
    gone = lambda *names: [docker("dst", "rm", "-f", n, check=False) for n in names]

    # Without leave to replace, nothing at all changes.
    seed("mkdir sub; echo old > top; echo old > sub/s")
    app("two", "-v", "/srv/arr/data:/data", "-v", "/srv/arr/data/sub:/sub")
    a = back_up("two")["archive_name"]
    gone("two")
    on("dst", "sh", "-c", "cd /srv/arr/data; echo mine > sub/extra; echo changed > sub/s")
    r = restore(a)
    expect("folders that hold files are refused, also inside each other", (r.get("ok"), "replace_folders" in r.get("error", ""), tree()), (False, True, ["./sub/extra:mine", "./sub/s:changed", "./top:old"]))
    on("dst", "rm", "-rf", "/srv/arr")
    r = restore(a)
    expect("on an empty computer both come back", (r.get("ok"), tree()), (True, ["./sub/s:old", "./top:old"]))
    gone("two")

    # Three levels in every order that Docker could list them in. The outer backup does not have the one in the middle.
    for outer, mid, deep in (("/a", "/b", "/c"), ("/a", "/c", "/b"), ("/b", "/a", "/c"), ("/b", "/c", "/a"), ("/c", "/a", "/b"), ("/c", "/b", "/a")):
        seed("mkdir -p mid/deep; echo old > top; echo old > mid/m; echo old > mid/deep/d")
        app("three", "-v", f"/srv/arr/data:{outer}", "-v", f"/srv/arr/data/mid:{mid}", "-v", f"/srv/arr/data/mid/deep:{deep}")
        a = back_up("three", leave_out=[f"{outer}/mid"])["archive_name"]
        gone("three")
        on("dst", "sh", "-c", "cd /srv/arr/data; echo changed > top; rm mid/m; echo changed > mid/deep/d")
        restore(a, replace_folders=True)
        expect(f"three folders inside each other all come back ({outer} {mid} {deep})", tree(), ["./mid/deep/d:old", "./mid/m:old", "./top:old"])
        gone("three")

    # A single file from inside such a folder
    seed("mkdir sub; echo old > top; echo old > sub/app.conf; echo old > sub/s")
    app("file", "-v", "/srv/arr/data:/data", "-v", "/srv/arr/data/sub/app.conf:/etc/app.conf")
    a = back_up("file", leave_out=["/data/sub/app.conf"])["archive_name"]
    for change in ("echo changed > sub/app.conf", "rm sub/app.conf"):
        gone("file")
        on("dst", "sh", "-c", f"cd /srv/arr/data; echo changed > top; {change}")
        restore(a, replace_folders=True)
        expect(f"a single file inside comes back ({change[:4]})", (tree(), docker("dst", "exec", "file", "cat", "/etc/app.conf")), (["./sub/app.conf:old", "./sub/s:old", "./top:old"], "old"))
    gone("file")

    # What a pattern of the inner folder left out stays, although the outer folder is replaced.
    seed("mkdir -p sub/cache; echo old > top; echo old > sub/s; echo old > sub/cache/c")
    app("one", "-v", "/srv/arr/data:/data", "-v", "/srv/arr/data/sub:/sub")
    a = back_up("one", leave_out=["/sub/cache"])["archive_name"]
    gone("one")
    on("dst", "sh", "-c", "cd /srv/arr/data; echo changed > sub/s; echo live > sub/cache/live; echo junk > junk")
    restore(a, replace_folders=True)
    expect("a pattern for the inner folder counts in one container", tree(), ["./sub/cache/c:old", "./sub/cache/live:live", "./sub/s:old", "./top:old"])
    gone("one")
    names = ["q-1top", "q-2sub"]
    app(names[0], "-v", "/srv/arr/data:/data")
    app(names[1], "-v", "/srv/arr/data/sub:/sub")
    api("dst", "POST", "/api/container-settings", {"target": "container:q-2sub", "leave_out": ["/sub/cache"]})
    on("dst", "rm", "/srv/arr/data/sub/cache/live")
    a = api("dst", "POST", "/api/backup/stack?sync=1", {"stack": "q", "containers": names})["archive_name"]
    for how in ("undo", "keep"):
        gone(*names)
        on("dst", "sh", "-c", "cd /srv/arr/data; echo changed > sub/s; echo live > sub/cache/live; echo junk > junk")
        r = api("dst", "POST", "/api/restore/stack/execute?sync=1", {"archive_filename": a, "mode": "direct", "replace_folders": True, "if_one_fails": how})
        expect(f"and in a stack ({how})", (r.get("ok"), r.get("error"), tree()), (True, "", ["./sub/cache/c:old", "./sub/cache/live:live", "./sub/s:old", "./top:old"]))


def scenario_db_part():
    """A database in a part of a volume that holds other things as well."""
    reset("dst")
    docker("dst", "run", "--rm", "-v", "all:/v", "alpine:3.19", "sh", "-c", "mkdir -p /v/pg /v/other; echo old > /v/other/f; echo old > /v/top")
    docker("dst", "run", "-d", "--name", "part", "--mount", "type=volume,src=all,dst=/var/lib/postgresql/data,volume-subpath=pg", "-e", "POSTGRES_PASSWORD=x", "postgres:15-alpine")
    sql = lambda q: docker("dst", "exec", "part", "psql", "-U", "postgres", "-Atc", q, check=False)
    look = lambda: docker("dst", "run", "--rm", "-v", "all:/v:ro", "alpine:3.19", "sh", "-c", "cat /v/other/f /v/top", check=False).split()
    ready = lambda: wait("the database", lambda: docker("dst", "exec", "part", "pg_isready", "-h", "127.0.0.1", "-U", "postgres"))
    ready()
    sql("create table t as select 1 as v")
    full = back_up("part")["archive_name"]
    docker("dst", "run", "--rm", "-v", "all:/v", "alpine:3.19", "sh", "-c", "echo newer > /v/other/f")
    sql("update t set v = 2")
    small = back_up("part", style="changes")["archive_name"]
    for name, archive, options, want in (("the dump", full, {"db_source": "dump"}, (["old", "old"], "1")), ("a small backup", small, {}, (["newer", "old"], "2"))):
        for what in ("over the old volume", "on an empty computer"):
            docker("dst", "rm", "-f", "part")
            if what != "over the old volume":
                docker("dst", "volume", "rm", "all")
            r = restore(archive, **options)
            check(f"{name} is restored {what}", r.get("ok"), r.get("error"))
            if r.get("ok"):
                ready()
                expect(f"{name}, {what}: the database and all beside it are back", (look(), sql("select v from t")), want)


def scenario_db_folder():
    """A database that ran during the backup, with its data in a folder of the host that is missing or empty now."""
    reset("dst")
    ready = lambda: wait("the database", lambda: docker("dst", "exec", "inn", "pg_isready", "-h", "127.0.0.1", "-U", "postgres"))
    on("dst", "sh", "-c", "rm -rf /srv/app; mkdir -p /srv/app/pgdata")
    docker("dst", "run", "-d", "--name", "inn", "-v", "/srv/app/pgdata:/var/lib/postgresql/data", "-e", "POSTGRES_PASSWORD=x", "postgres:15-alpine")
    ready()
    docker("dst", "exec", "inn", "psql", "-U", "postgres", "-c", "create table t as select 7 as v")
    one = back_up("inn")["archive_name"]
    stack = api("dst", "POST", "/api/backup/stack?sync=1", {"stack": "s", "containers": ["inn"]})["archive_name"]
    for name, run in (("alone", lambda: restore(one)), ("in a stack", lambda: api("dst", "POST", "/api/restore/stack/execute?sync=1", {"archive_filename": stack, "mode": "direct"})),
                      ("in a stack that is undone as a whole", lambda: api("dst", "POST", "/api/restore/stack/execute?sync=1", {"archive_filename": stack, "mode": "direct", "if_one_fails": "undo"}))):
        for folder, prepare in (("missing", "rm -rf /srv/app"), ("empty", "rm -rf /srv/app; mkdir -p /srv/app/pgdata")):
            docker("dst", "rm", "-f", "inn", check=False)
            on("dst", "sh", "-c", prepare)
            r = run()
            check(f"a database {name} is restored into a folder that is {folder}", r.get("ok"), r.get("error"))
            if r.get("ok"):
                ready()
                expect("with its data", docker("dst", "exec", "inn", "psql", "-U", "postgres", "-Atc", "select v from t", check=False), "7")
                expect("its owner, and nothing of DDD", on("dst", "sh", "-c", "stat -c '%u %a' /srv/app/pgdata; ls -A /srv/app/pgdata | grep -F .ddd", check=False), "70 700")
    on("dst", "rm", "-rf", "/srv/app")


def scenario_db_twice(volumes=False):
    """A database whose data a second mount shows as well: a folder above it, or the same volume or folder again."""
    reset("dst")
    pg = ["-e", "POSTGRES_PASSWORD=x"]
    data = "/var/lib/postgresql/data"
    part = lambda at, sub: ["--mount", f"type=volume,src=all,dst={at},volume-subpath={sub}"]
    in_volume = lambda text: docker("dst", "run", "--rm", "-v", "all:/v", "alpine:3.19", "sh", "-c", text, check=False)
    folder = lambda text: on("dst", "sh", "-c", text, check=False)
    ready = lambda: wait("the database", lambda: docker("dst", "exec", "two", "pg_isready", "-h", "127.0.0.1", "-U", "postgres"))
    sql = lambda q: docker("dst", "exec", "two", "psql", "-U", "postgres", "-Atc", q, check=False)
    cases = (
        # name, how to begin, what the container gets, how to change and to delete everything, what is beside the database
        ("a folder above it", lambda: folder("mkdir -p /srv/app/etc /srv/app/pgdata; echo old > /srv/app/etc/f; chown 70:70 /srv/app/pgdata"), ["--user", "70:70", "-v", "/srv/app:/app", "-v", f"/srv/app/pgdata:{data}"],
         lambda: folder("echo changed > /srv/app/etc/f; echo x > /srv/app/junk"), lambda: folder("rm -rf /srv/app"), lambda: folder("cat /srv/app/etc/f; ls -A /srv/app").split(), ["old", "etc", "pgdata"]),
        ("the same folder twice", lambda: folder("mkdir -p /srv/app/etc /srv/app/pgdata; echo old > /srv/app/etc/f"), ["-v", "/srv/app:/app", "-v", "/srv/app:/data", "-e", "PGDATA=/data/pgdata"],
         lambda: folder("echo changed > /srv/app/etc/f; echo x > /srv/app/junk"), lambda: folder("rm -rf /srv/app"), lambda: folder("cat /srv/app/etc/f; ls -A /srv/app").split(), ["old", "etc", "pgdata"]),
        ("two folders above it", lambda: folder("mkdir -p /srv/app/etc /srv/app/store/pgdata; echo old > /srv/app/etc/f; echo old > /srv/app/store/g"), ["-v", "/srv/app:/app", "-v", "/srv/app/store:/store", "-v", f"/srv/app/store/pgdata:{data}"],
         lambda: folder("echo changed > /srv/app/etc/f; echo changed > /srv/app/store/g; echo x > /srv/app/junk"), lambda: folder("rm -rf /srv/app"), lambda: folder("cat /srv/app/etc/f /srv/app/store/g; ls -A /srv/app /srv/app/store").split(), ["old", "old", "/srv/app:", "etc", "store", "/srv/app/store:", "g", "pgdata"]),
        ("two parts of a volume", lambda: in_volume("mkdir -p /v/pg /v/cfg; echo old > /v/cfg/f"), part("/etc/app", "cfg") + part(data, "pg"),
         lambda: in_volume("echo changed > /v/cfg/f; echo x > /v/junk"), lambda: docker("dst", "volume", "rm", "all", check=False), lambda: in_volume("cat /v/cfg/f; ls -A /v").split(), ["old", "cfg", "pg"]),
        ("a server that is not root", lambda: in_volume("mkdir -p /v/pg /v/cfg; echo old > /v/cfg/f; chown 70:70 /v/pg"), ["--user", "70:70"] + part(data, "pg"),
         lambda: in_volume("echo changed > /v/cfg/f; echo x > /v/junk"), lambda: docker("dst", "volume", "rm", "all", check=False), lambda: in_volume("cat /v/cfg/f; ls -A /v").split(), ["old", "cfg", "pg"]),
    )
    for name, begin, mounts, change, clear, look, want in cases[3:] if volumes else cases[:3]:
        begin()
        docker("dst", "run", "-d", "--name", "two", *mounts, *pg, "postgres:15-alpine")
        ready()
        sql("create table t as select 1 as v")
        sql("alter system set work_mem = '7MB'")
        full = back_up("two")["archive_name"]
        sql("update t set v = 2")
        small = back_up("two", style="changes")["archive_name"]
        check(f"{name}: a small backup has no files of the database", "/base/" not in str(api("dst", "GET", f"/api/backups/{small}/inspect")))
        for archive, v in ((full, "1"), (small, "2")):
            for what in ("over the old", "on an empty computer"):
                docker("dst", "rm", "-f", "two")
                (change if what == "over the old" else clear)()
                r = restore(archive, replace_folders=what == "over the old")
                check(f"{name}: version {v} is restored {what}", r.get("ok"), r.get("error"))
                if r.get("ok"):
                    ready()
                    expect(f"{name}: version {v} and all beside it are back {what}", (look(), sql("select v from t"), sql("show work_mem")), (want, v, "7MB"))
        docker("dst", "rm", "-f", "two", check=False)
        clear()


def scenario_db_twice_volumes():
    scenario_db_twice(True)


def scenario_db_helper():
    """In a stack, a service that gets the folder ready comes before the database, and has the same volume."""
    reset("dst")
    pg = ["-e", "POSTGRES_PASSWORD=x"]
    data = "/var/lib/postgresql/data"
    ready = lambda: wait("the database", lambda: docker("dst", "exec", "two", "pg_isready", "-h", "127.0.0.1", "-U", "postgres"))
    sql = lambda q: docker("dst", "exec", "two", "psql", "-U", "postgres", "-Atc", q, check=False)
    label = lambda s, *more: [x for l in (f"project=q", f"service={s}", *more) for x in ("--label", f"com.docker.compose.{l}")]
    docker("dst", "run", "-d", "--init", "--name", "q-ready-1", *label("ready"), "-v", "qdata:/d", "alpine:3.19", "sleep", "infinity")
    docker("dst", "run", "-d", "--name", "two", *label("db", "depends_on=ready:service_started:false"), "-v", f"qdata:{data}", *pg, "postgres:15-alpine")
    ready()
    sql("create table t as select 1 as v")
    a = api("dst", "POST", "/api/backup/stack?sync=1", {"stack": "q", "containers": ["q-ready-1", "two"]})["archive_name"]
    r = api("dst", "POST", "/api/restore/stack/execute?sync=1", {"archive_filename": a, "mode": "sandbox", "target_suffix": "-copy", "if_one_fails": "keep"})
    check("one service after the other, that is refused before anything is changed", not r.get("ok") and "db_source" in r.get("error", "") and "copy" not in docker("dst", "ps", "-a", "--format", "{{.Names}}"), r.get("error"))
    for how in ("undo", "auto"):
        for what in ("over the old volume", "on an empty computer"):
            sql("update t set v = 3")
            docker("dst", "rm", "-f", "two", "q-ready-1", check=False)
            if what != "over the old volume":
                docker("dst", "volume", "rm", "qdata")
            r = api("dst", "POST", "/api/restore/stack/execute?sync=1", {"archive_filename": a, "mode": "direct", "if_one_fails": how})
            check(f"a stack with a helper before its database is restored {what} ({how})", r.get("ok"), r.get("error"))
            if r.get("ok"):
                ready()
                expect(f"and the database is as it was {what} ({how})", sql("select v from t"), "1")


def shared_stack(first, last, db_mounts, image="postgres:15-alpine", **options):
    """A stack q whose services q-ready-1 and q-late-1 have mounts of the database `two` between them. Returns its backup."""
    label = lambda s, *more: [x for l in ("project=q", f"service={s}", *more) for x in ("--label", f"com.docker.compose.{l}")]
    helper = lambda s, mounts, *more: docker("dst", "run", "-d", "--init", "--name", f"q-{s}-1", *label(s, *more), *mounts, "alpine:3.19", "sleep", "infinity")
    names = ["two"]
    if first:
        helper("ready", first)
        names.append("q-ready-1")
    docker("dst", "run", "-d", "--name", "two", *label("db", *(["depends_on=ready:service_started:false"] if first else [])), *db_mounts, "-e", "POSTGRES_PASSWORD=x", image)
    if last:
        helper("late", last, "depends_on=db:service_started:false")
        names.append("q-late-1")
    two_ready()
    two_sql("create table t as select 1 as v")
    return api("dst", "POST", "/api/backup/stack?sync=1", {"stack": "q", "containers": names, **options})["archive_name"]


def two_ready():
    wait("the database", lambda: docker("dst", "exec", "two", "pg_isready", "-h", "127.0.0.1", "-U", "postgres"))


def two_sql(q):
    return docker("dst", "exec", "two", "psql", "-U", "postgres", "-Atc", q, check=False)


def restore_shared(name, archive, **options):
    docker("dst", "rm", "-f", "two", "q-ready-1", "q-late-1", check=False)
    r = api("dst", "POST", "/api/restore/stack/execute?sync=1", {"archive_filename": archive, "mode": "direct", **options})
    check(f"{name}: the stack is restored", r.get("ok"), r.get("error"))
    if r.get("ok"):
        two_ready()
        expect(f"{name}: the database is as it was", two_sql("select v from t"), "1")
    return r


def scenario_db_helper_above():
    """A service of the stack has the folder of the database, and one above a folder of it. The outer one is filled first."""
    for name, first in (("a folder above the database", ["-v", "/srv/app:/app", "-v", "/srv/app/pgdata:/d"]),
                        ("a folder above another one of it", ["-v", "/srv/app/conf:/conf", "-v", "/srv/app/pgdata:/d"])):
        reset("dst")
        on("dst", "sh", "-c", "rm -rf /srv/app; mkdir -p /srv/app/pgdata /srv/app/conf/pg; echo old > /srv/app/conf/f; echo old > /srv/app/conf/pg/f")
        a = shared_stack(first, [], ["-v", "/srv/app/conf/pg:/conf", "-v", "/srv/app/pgdata:/var/lib/postgresql/data"])
        for what in ("over the old", "on an empty computer"):
            two_sql("update t set v = 3")
            docker("dst", "rm", "-f", "two", "q-ready-1", check=False)
            on("dst", "sh", "-c", "echo changed | tee /srv/app/conf/f > /srv/app/conf/pg/f" if what == "over the old" else "rm -rf /srv/app")
            restore_shared(f"{name}, {what}", a, replace_folders=what == "over the old")
            expect(f"{name}, {what}: and so is all beside it", on("dst", "sh", "-c", "cat /srv/app/conf/f /srv/app/conf/pg/f; ls -A /srv/app", check=False).split(), ["old", "old", "conf", "pgdata"])
    on("dst", "rm", "-rf", "/srv/app")


def scenario_db_helper_late():
    """A service after the database has its volume too. An old Docker leaves the database for last when the volume exists."""
    reset("dst")
    a = shared_stack([], ["-v", "qdata:/d"], ["-v", "qdata:/var/lib/postgresql/data"])
    for how in ("undo", "auto"):
        two_sql("update t set v = 3")
        restore_shared(f"a helper after its database ({how})", a, if_one_fails=how)


def scenario_db_helper_version():
    """Only the image tells that the files do not open and the dump is needed, and a service before has the same volume."""
    reset("dst")
    need("dst", "postgres:15-alpine")
    need("dst", "postgres:16-alpine")
    docker("dst", "tag", "postgres:15-alpine", "mydb:latest")
    a = shared_stack(["-v", "qdata:/d"], [], ["-v", "qdata:/var/lib/postgresql/data"], "mydb:latest", include_image="never", quiesce="stop")
    docker("dst", "rm", "-f", "two", "q-ready-1")
    docker("dst", "rmi", "-f", image_id("postgres:15-alpine"))  # with every name it has
    docker("dst", "tag", "postgres:16-alpine", "mydb:latest")
    for what in ("on an empty computer", "over the old volume"):
        docker("dst", "rm", "-f", "two", "q-ready-1", check=False)
        if what != "over the old volume":
            docker("dst", "volume", "rm", "qdata")
        r = restore_shared(f"a newer server, {what}", a)
        check(f"a newer server, {what}: the dump was used", "rebuilt from its dump" in str(r), [(x.get("image"), x.get("warnings"), x.get("logs")) for x in r.get("restored_services", [])])
        two_sql("update t set v = 3")
    docker("dst", "rm", "-f", "two", "q-ready-1", check=False)
    docker("dst", "volume", "rm", "qdata")
    r = api("dst", "POST", "/api/restore/stack/execute?sync=1", {"archive_filename": a, "mode": "direct", "if_one_fails": "keep"})
    check("one service after the other, that is refused", not r.get("ok") and "if_one_fails" in r.get("error", ""), r)
    need("dst", "postgres:15-alpine")


def scenario_db_helper_undone():
    """The dump does not load, and a service before made the new volume. All of it goes, and nobody is told that data is lost."""
    reset("dst")
    shared_stack(["-v", "qdata:/d"], [], ["-v", "qdata:/var/lib/postgresql/data"])
    # A function from a library that only this container has: the dump is fine, but no other server can load it.
    docker("dst", "exec", "two", "sh", "-c", 'd=$(pg_config --pkglibdir) && cp "$d/plpgsql.so" "$d/mine.so"')
    two_sql("create function mine() returns language_handler as '$libdir/mine', 'plpgsql_call_handler' language c")
    a = api("dst", "POST", "/api/backup/stack?sync=1", {"stack": "q", "containers": ["q-ready-1", "two"]})["archive_name"]
    docker("dst", "rm", "-f", "two", "q-ready-1")
    docker("dst", "volume", "rm", "qdata")
    r = api("dst", "POST", "/api/restore/stack/execute?sync=1", {"archive_filename": a, "mode": "direct"})
    check("a dump that does not load is undone as a whole", not r.get("ok") and "mine" in r.get("error", "") and r.get("undone") is True and "is gone" not in str(r), r)
    expect("and nothing of it is left", docker("dst", "volume", "ls", "-q", "-f", "name=qdata") + docker("dst", "ps", "-aq", "-f", "name=two"), "")


def scenario_db_helper_twice():
    """The volume is saved through one mount of the database, its data is in another, and a service before has it as well."""
    reset("dst")
    a = shared_stack(["-v", "qdata:/d"], [], ["-v", "qdata:/app", "-v", "qdata:/data", "-e", "PGDATA=/data/pg"], exclude=["two:/data"])
    for what in ("over the old volume", "on an empty computer"):
        two_sql("update t set v = 3")
        docker("dst", "rm", "-f", "two", "q-ready-1", check=False)
        if what != "over the old volume":
            docker("dst", "volume", "rm", "qdata")
        restore_shared(f"a volume with two places in the database, {what}", a)


def scenario_live_drive():
    """A volume here can be a network drive although the backup holds files for it. Nothing is written there."""
    reset("dst")
    docker("dst", "run", "-d", "--init", "--name", "tv", "-v", "films:/films", "alpine:3.19", "sh", "-c", "echo old > /films/f; sleep 9999")
    wait("the file", lambda: docker("dst", "exec", "tv", "cat", "/films/f") == "old")
    a = back_up("tv")["archive_name"]
    docker("dst", "rm", "-f", "tv")
    docker("dst", "volume", "rm", "films")
    docker("dst", "volume", "create", "--opt", "type=nfs", "--opt", "device=:/films", "--opt", "o=addr=127.0.0.1,rw", "films")
    for mode in ("direct", "compose"):
        r = api("dst", "POST", "/api/restore/execute?sync=1", {"archive_filename": a, "mode": mode})
        check(f"a drive of this computer is not overwritten ({mode})", not r.get("ok") and "is a network drive" in r.get("error", ""), r.get("error"))
    check("and it is still there", "films" in docker("dst", "volume", "ls", "-q").split())


def scenario_network_drive():
    """A volume on a NAS is connected again and never written to."""
    reset("dst")
    docker("dst", "run", "-d", "--name", "nas", "alpine:3.19", "sh", "-c",
           "apk add -q samba-server samba-common-tools && adduser -D -H me && (echo hush; echo hush) | smbpasswd -s -a me && mkdir /films && echo old > /films/f && "
           "printf '[global]\\nserver min protocol=SMB2\\n[films]\\npath=/films\\nread only=no\\nforce user=root\\n' > /etc/samba/smb.conf && exec smbd -F --no-process-group")
    wait("the NAS", lambda: docker("dst", "exec", "nas", "sh", "-c", "netstat -ltn | grep :445"))
    ip = docker("dst", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", "nas")
    docker("dst", "volume", "create", "--opt", "type=cifs", "--opt", f"device=//{ip}/films", "--opt", "o=username=me,password=hush,vers=3.0", "films")
    docker("dst", "run", "-d", "--init", "--name", "tv", "-v", "films:/films", "alpine:3.19", "sleep", "infinity")
    full = back_up("tv")["archive_name"]
    bare = back_up("tv", include_secrets=False)["archive_name"]
    docker("dst", "exec", "nas", "sh", "-c", "echo newer > /films/f; echo later > /films/g")
    clear = lambda: (docker("dst", "rm", "-f", "tv", check=False), docker("dst", "volume", "rm", "films", check=False))
    run = lambda a, **b: api("dst", "POST", "/api/restore/execute?sync=1", {"archive_filename": a, "mode": "direct", **b})
    clear()
    g = api("dst", "POST", "/api/restore/preflight", {"archive_filename": bare})["guide"]["drives"]
    expect("the guide knows the drive and that its login is missing", [(d["name"], d["address"], d["needs_login"]) for d in g], [("films", f"//{ip}/films", True)])
    r = run(full)
    check("the drive is connected again", r.get("ok"), r.get("error"))
    expect("with what is on it now", docker("dst", "exec", "tv", "cat", "/films/f", "/films/g", check=False), "newer\nlater")
    clear()
    r = run(bare)
    check("without a login nothing starts", not r.get("ok") and "no login" in r.get("error", ""), r)
    r = run(bare, network_drives=[{"name": "films", "user": "me", "password": "wrong"}])
    check("nor with a wrong one, and it stays secret", not r.get("ok") and "permission denied" in r.get("error", "") and "wrong" not in str(r), r)
    expect("and nothing is left of the attempts", docker("dst", "volume", "ls", "-q", "-f", "name=films") + docker("dst", "volume", "ls", "-q", "-f", "name=ddd-try") + docker("dst", "ps", "-aq", "-f", "name=tv"), "")
    r = run(bare, network_drives=[{"name": "films", "user": "me", "password": "hush"}])
    check("with the login it is connected", r.get("ok") and docker("dst", "exec", "tv", "cat", "/films/g") == "later", r.get("error"))
    clear()
    r = run(full, network_drives=[{"name": "films", "use_as": "volume"}])
    check("or it becomes an ordinary volume with the files of the backup", r.get("ok") and docker("dst", "exec", "tv", "cat", "/films/f") == "old", r.get("error"))
    expect("the drive itself never changed", docker("dst", "exec", "nas", "cat", "/films/f", "/films/g"), "newer\nlater")
    r = api("dst", "POST", "/api/restore/execute?sync=1", {"archive_filename": full, "mode": "sandbox", "target_name": "tv-copy"})
    check("a copy does not get the drive", r.get("ok") and "cifs" not in docker("dst", "exec", "tv-copy", "mount"), r.get("error"))


def scenario_nested():
    """Two services, one with a folder inside the other's, and one path that belongs to the computer."""
    reset("dst")
    on("dst", "sh", "-c", "mkdir -p /srv/nest/db /srv/nest/web && echo top > /srv/nest/top && echo row > /srv/nest/db/row && echo page > /srv/nest/web/page")
    clock = ["-v", "/etc/hosts:/clock:ro"]
    docker("dst", "run", "-d", "--name", "n-db", "-v", "/srv/nest/db:/db", *clock, "alpine:3.19", "sleep", "infinity")
    docker("dst", "run", "-d", "--name", "n-all", "-v", "/srv/nest:/all", "alpine:3.19", "sleep", "infinity")
    b = api("dst", "POST", "/api/backup/stack?sync=1", {"stack": "nest", "containers": ["n-db", "n-all"]})
    check("backup of nested folders", b.get("ok"), b)
    docker("dst", "rm", "-f", "n-db", "n-all")
    on("dst", "sh", "-c", "echo changed > /srv/nest/db/row; echo junk > /srv/nest/junk")
    for replace in (False, True):
        if not replace:
            on("dst", "rm", "-rf", "/srv/nest")
        else:
            docker("dst", "rm", "-f", "n-db", "n-all")
            on("dst", "sh", "-c", "echo changed > /srv/nest/db/row; echo changed > /srv/nest/top")
        r = api("dst", "POST", "/api/restore/stack/execute?sync=1", {"archive_filename": b["archive_name"], "mode": "direct", "replace_folders": replace})
        check(f"nested folders restored (replace {replace})", r.get("ok"), r.get("error"))
        show(r)
        expect("all of it is back", [host_file(f"/srv/nest/{f}") for f in ("top", "db/row", "web/page")], ["top", "row", "page"])
        expect("both containers see the same folder", [docker("dst", "exec", c, "cat", f, check=False) for c, f in (("n-db", "/db/row"), ("n-all", "/all/db/row"))], ["row", "row"])
        docker("dst", "exec", "n-db", "sh", "-c", "echo live > /db/live")
        expect("and stay in the same folder", docker("dst", "exec", "n-all", "cat", "/all/db/live", check=False), "live")
        check("the computer's own file is used", any("/etc/hosts" in w for w in r.get("warnings", [])), r.get("warnings"))


def scenario_pick():
    """Leaving things out, the whole host as a mount, cancelling, and being told about failures."""
    reset("dst")
    on("dst", "sh", "-c", "mkdir -p /srv/pick/config /srv/pick/media && echo keep > /srv/pick/config/a && echo film > /srv/pick/media/film")
    docker("dst", "run", "-d", "--name", "pick", "-v", "/srv/pick/config:/config", "-v", "/srv/pick/media:/media", "-v", "/:/rootfs:ro", "-v", "/sys:/sys2:ro", "alpine:3.19", "sleep", "infinity")
    b = api("dst", "POST", "/api/backup/container?sync=1", {"container": "pick", "exclude": ["/media"]})
    check("backup without the media folder", b.get("ok") and b.get("status") == "complete" and b.get("backup_scope") == "custom", b)
    check("the whole computer is not in it", b.get("uncompressed_bytes", 1 << 40) < 1 << 20 and any("whole computer" in w for w in b.get("warnings", [])), b)
    scan = api("dst", "GET", f"/api/backups/{b['archive_name']}/inspect")["scan"]
    names = [e["path"] for e in scan["entries"]]
    check("config is in, media is not", any(n.endswith("/a") for n in names) and not any("film" in n for n in names), names)
    docker("dst", "rm", "-f", "pick")
    on("dst", "rm", "-rf", "/srv/pick/config")
    on("dst", "sh", "-c", "mkdir -p /etc/trap2; ln -s /etc/trap2 /srv/pick/config")
    r = api("dst", "POST", "/api/restore/execute?sync=1", {"archive_filename": b["archive_name"], "mode": "direct", "replace_folders": True})
    check("a folder that has become a link into the system is refused", not r.get("ok") and "Security error" in r.get("error", "") and on("dst", "ls", "-A", "/etc/trap2") == "", r)
    on("dst", "rm", "/srv/pick/config")
    r = api("dst", "POST", "/api/restore/execute?sync=1", {"archive_filename": b["archive_name"], "mode": "direct"})
    check("it comes back in place", r.get("ok"), r.get("error"))
    show(r)
    expect("with what was left out as it is", [docker("dst", "exec", "pick", "cat", f, check=False) for f in ("/config/a", "/media/film")], ["keep", "film"])
    g = api("dst", "POST", "/api/restore/preflight", {"archive_filename": b["archive_name"]})["guide"]
    expect("the guide knows this computer", g["same_host"], "yes")
    expect("and what is in its folders", {f["host"]: (f["state"], f["plan"], f["archived"]) for f in g["folders"] if f["host"].startswith("/srv")},
           {"/srv/pick/config": ("used", "restore", True), "/srv/pick/media": ("used", "as_is", False)})

    # Cancel: random data, so that packing it takes a while
    docker("dst", "run", "-d", "--name", "big", "-v", "bigdata:/d", "alpine:3.19", "sh", "-c", "head -c 700000000 /dev/urandom > /d/x; touch /d/done; sleep infinity")
    wait("big file", lambda: docker("dst", "exec", "big", "ls", "/d/done", check=False) == "/d/done", 90)
    job = api("dst", "POST", "/api/backup/container", {"container": "big", "quiesce": "pause"})["job_id"]
    wait("the copy to start", lambda: docker("dst", "ps", "-q", "-f", "label=ddd.job=" + job), 30)
    expect("cancel is accepted", api("dst", "POST", f"/api/jobs/{job}/cancel").get("ok"), True)
    state = lambda: api("dst", "GET", f"/api/jobs/{job}")["job"]["status"]
    wait("the job to end", lambda: state() not in ("queued", "running"), 30)
    expect("job is cancelled", state(), "cancelled")
    expect("container is not left paused", docker("dst", "inspect", "-f", "{{.State.Status}}", "big"), "running")
    left = docker("dst", "run", "--rm", "-v", "ddd_backups:/b", "alpine:3.19", "ls", "-A", "/b").split("\n")
    expect("nothing of it is left", sorted(left), sorted([".ddd", ".ddd-mount-ok", b["archive_name"]]))
    check("a finished job cannot be cancelled", not api("dst", "POST", f"/api/jobs/{job}/cancel").get("ok"))

    # Schedules: a failure must be seen
    docker("dst", "run", "-d", "--name", "ear", "alpine:3.19", "sh", "-c", "while true; do printf 'HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n' | nc -l -p 9000; done")
    ip = docker("dst", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", "ear")
    r = api("dst", "POST", "/api/settings", {"notify_url": "ftp://x/y"})
    check("an address that is not http or https is refused with an explanation", not r.get("ok") and "http" in r.get("error", ""), r)
    expect("address is saved", api("dst", "POST", "/api/settings", {"notify_url": f"http://{ip}:9000/ddd", "notify_on": "problems"}).get("ok"), True)
    expect("test message", api("dst", "POST", "/api/settings/test-notify").get("ok"), True)
    expect("health is good before", api("dst", "GET", "/api/health").get("backups_ok"), True)
    s = api("dst", "POST", "/api/schedules", {"id": "", "target_kind": "container", "target_name": "gone", "schedule": "0 3 1 1 *"})
    check("a missing target is pointed out", "no container 'gone'" in s.get("warning", ""), s)
    sid = s["schedule"]["id"]
    api("dst", "POST", f"/api/schedules/{sid}/run")
    wait("the schedule to fail", lambda: api("dst", "GET", "/api/health").get("backups_ok") is False, 30)
    one = [x for x in api("dst", "GET", "/api/schedules")["schedules"] if x["id"] == sid][0]
    check("the schedule says why", one["last_status"] == "failed" and one["last_error"], one)
    wait("the message", lambda: "DDD backup FAILED" in docker("dst", "logs", "ear"), 15)
    api("dst", "DELETE", f"/api/schedules/{sid}")
    expect("health is good again without it", api("dst", "GET", "/api/health").get("backups_ok"), True)

    # Retention only touches what the schedule made
    s = api("dst", "POST", "/api/schedules", {"id": "", "target_kind": "container", "target_name": "pick", "schedule": "0 3 1 1 *", "keep_last": 1, "exclude": ["pick:/media"]})["schedule"]
    for n in range(2):
        time.sleep(1.1)  # archive names carry the second
        j = api("dst", "POST", f"/api/schedules/{s['id']}/run")["job_id"]
        wait("scheduled backup", lambda: api("dst", "GET", f"/api/jobs/{j}")["job"]["status"] == "done", 60)
    have = [a["filename"] for a in api("dst", "GET", "/api/backups")["archives"] if a["target_name"] == "pick"]
    check("one scheduled archive is kept, and the manual one", len(have) == 2 and b["archive_name"] in have, have)


# ---------------------------------------------------------------- images and other databases

def carry(archive, change=None):
    """Move an archive from this scenario's host to the same host after everything on it is gone."""
    data = api("dst", "GET", f"/api/backups/{archive}/download")
    if not isinstance(data, bytes):
        raise RuntimeError(f"download failed: {data}")
    reset("dst")
    up = api("dst", "POST", f"/api/backups/upload?filename={archive}", raw=change(data) if change else data)
    if not up.get("ok"):
        raise RuntimeError(f"upload failed: {up}")


def back_up(name, **options):
    r = api("dst", "POST", "/api/backup/container?sync=1", {"container": name, **options})
    check(f"backup of {name}", r.get("ok") and r.get("status") == "complete", json.dumps(r)[:900])
    say("        how:", r.get("db_method"), "|", r.get("warnings"), "|", r.get("total_wall_ms"), "ms")
    return r


def restore(archive, **options):
    r = api("dst", "POST", "/api/restore/execute?sync=1", {"archive_filename": archive, "mode": "direct", **options})
    show(r)
    say("        notes:", r.get("warnings"), r.get("db_import_message"))
    return r


def started(name):
    return docker("dst", "inspect", "-f", "{{.State.Status}} {{.State.StartedAt}}", name)


def build(tag, text):
    docker("dst", "build", "-q", "-t", tag, "-", inp=f"FROM alpine:3.19\nRUN echo {text} > /made-here\nCMD [\"sleep\",\"infinity\"]\n".encode())


def image_id(tag):
    return docker("dst", "image", "inspect", "-f", "{{.Id}}", tag, check=False)


def forge_image(data):
    """The same archive, but its image file calls itself alpine:3.19."""
    evil = subprocess.run(["docker", "exec", f"ddd-drill-{real('dst')}", "docker", "save", "alpine:3.19"], capture_output=True, check=True).stdout
    src, out = tarfile.open(fileobj=io.BytesIO(data)), io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as dst:
        for m in src:
            body = src.extractfile(m).read() if m.isfile() else None
            if m.name == "image/image.tar":
                body = evil
            elif m.name == "checksums.sha256":
                lines = [l for l in body.decode().split("\n") if l and not l.endswith("image/image.tar")]
                body = "\n".join(lines + [f"{hashlib.sha256(evil).hexdigest()}  image/image.tar", ""]).encode()
            if body is not None:
                m.size = len(body)
            dst.addfile(m, io.BytesIO(body) if body is not None else None)
    return out.getvalue()


OWN = """
name: own
services:
  one: { image: "made-here:1", volumes: [ "own:/d" ] }
  two: { image: "made-here:1" }
  plain: { image: "alpine:3.19", command: ["sleep", "infinity"] }
volumes: { own: {} }
"""


def scenario_own_image():
    reset("dst")
    docker("dst", "rmi", "-f", "made-here:1", check=False)
    build("made-here:1", "original")
    on("dst", "mkdir", "-p", "/srv/shop")
    on("dst", "sh", "-c", "cat > /srv/shop/own.yml", inp=OWN.encode())
    docker("dst", "compose", "-f", "/srv/shop/own.yml", "up", "-d")
    names = ["own-one-1", "own-two-1", "own-plain-1"]
    r = api("dst", "POST", "/api/backup/stack?sync=1", {"stack": "own", "containers": names})
    check("stack backup", r.get("ok") and r.get("status") == "complete", json.dumps(r)[:1500])
    saved = [c["container_name"] for c in r["containers"] if c["image_saved"]]
    check("the shared image is saved once, the public one is not", len(saved) == 1 and saved[0] != "own-plain-1", saved)
    single = back_up("own-one-1")
    check("single backup carries it too", single.get("image_saved"), single)
    never = back_up("own-one-1", include_image="never")
    check("leaving it out is warned about", "on this computer only" in str(never.get("warnings")), never.get("warnings"))
    keep = {a: api("dst", "GET", f"/api/backups/{a}/download") for a in (single["archive_name"], never["archive_name"])}

    first = image_id("made-here:1")
    carry(r["archive_name"])
    docker("dst", "rmi", "-f", "made-here:1")
    expect("image is gone", image_id("made-here:1"), "")
    g = api("dst", "POST", "/api/restore/stack/preflight", {"archive_filename": r["archive_name"]})["guide"]
    expect("guide knows the image is in the backup", {i["image"]: i["state"] for i in g["images"]}.get("made-here:1"), "saved")
    other = [n for n in names[:2] if n not in saved]
    x = api("dst", "POST", "/api/restore/stack/execute?sync=1", {"archive_filename": r["archive_name"], "mode": "direct", "selected_services": other, "target_suffix": ""})
    check("a service whose image is in another one's archive", x.get("ok"), x.get("error"))
    expect("it runs the saved image", docker("dst", "exec", other[0], "cat", "/made-here", check=False), "original")
    expect("nothing left untagged", image_id("made-here:1"), first)

    for a, data in keep.items():
        api("dst", "POST", f"/api/backups/upload?filename={a}", raw=data)
    docker("dst", "rm", "-f", *other)
    docker("dst", "rmi", "-f", "made-here:1")
    x = restore(never["archive_name"], mode="sandbox")
    check("without it the restore says why it cannot", not x.get("ok") and "does not hold the image" in x.get("error", ""), x.get("error"))

    build("made-here:1", "newer")
    newer = image_id("made-here:1")
    x = restore(single["archive_name"], mode="sandbox", target_name="here")
    check("another build here is used, with a warning", x.get("ok") and "another build" in str(x.get("warnings")), x)
    expect("the one here ran", docker("dst", "exec", "here", "cat", "/made-here", check=False), "newer")
    x = restore(single["archive_name"], mode="sandbox", target_name="exact", image_source="backup")
    check("the exact one on request", x.get("ok") and ":ddd-" in x.get("image", ""), x)
    expect("the saved one ran", docker("dst", "exec", "exact", "cat", "/made-here", check=False), "original")
    expect("the tag here was left alone", image_id("made-here:1"), newer)

    # An archive from a stranger must not swap an image other containers rely on.
    docker("dst", "rm", "-f", "exact", "here")
    ids = docker("dst", "images", "-q", "made-here").split()
    docker("dst", "rmi", "-f", *set(ids))
    build("fake:1", "fake")
    docker("dst", "tag", "fake:1", "tmp:1")
    real_alpine = image_id("alpine:3.19")
    data = keep[single["archive_name"]]
    forged = forge_image(data)
    docker("dst", "tag", "fake:1", "alpine:3.19")
    mine = image_id("alpine:3.19")
    api("dst", "POST", "/api/backups/upload?filename=forged_1.tar.gz", raw=forged)
    x = restore("forged_1.tar.gz", mode="sandbox", target_name="forged")
    check("a forged image is refused", not x.get("ok") and "could not be loaded" in str(x.get("warnings")), x)
    expect("and cannot take over a tag", image_id("alpine:3.19"), mine)
    docker("dst", "tag", real_alpine, "alpine:3.19")


def scenario_makers():
    """Databases of other makers, and logins that are in files. All of them come back from a dump, made without secrets."""
    reset("dst")
    for img in ("lscr.io/linuxserver/mariadb:latest", "bitnamilegacy/postgresql:16"):
        need("dst", img)
    on("dst", "sh", "-c", "mkdir -p /srv/names; echo keeper > /srv/names/user; echo s3cret > /srv/names/pw; echo crm > /srv/names/db; chmod -R a+rX /srv/names")
    docker("dst", "run", "-d", "--name", "lsio", "-v", "lsio:/config", "-e", "MYSQL_ROOT_PASSWORD=rootpw", "lscr.io/linuxserver/mariadb:latest")
    run_bitnami = lambda: docker("dst", "run", "-d", "--name", "bitnami", "-v", "bitnami:/bitnami/postgresql", "-e", "POSTGRESQL_PASSWORD=bitpw1", "bitnamilegacy/postgresql:16")
    run_bitnami()
    docker("dst", "run", "-d", "--name", "secret", "-v", "secret:/var/lib/postgresql/data", "-v", "/srv/names:/run/names:ro", "-e", "POSTGRES_USER_FILE=/run/names/user",
           "-e", "POSTGRES_PASSWORD_FILE=/run/names/pw", "-e", "POSTGRES_DB_FILE=/run/names/db", "postgres:15-alpine")
    docker("dst", "run", "-d", "--name", "plain", "-v", "plain:/var/lib/postgresql/data", "-e", "POSTGRES_PASSWORD=postgres", "postgres:15-alpine")
    ask = {
        "plain": lambda q: docker("dst", "exec", "plain", "psql", "-U", "postgres", "-h", "127.0.0.1", "-Atc", q, check=False),
        "lsio": lambda q: docker("dst", "exec", "lsio", "mariadb", "-uroot", "-N", "-e", q, check=False),
        "bitnami": lambda q: docker("dst", "exec", "-e", "PGPASSWORD=bitpw1", "bitnami", "psql", "-U", "postgres", "-h", "127.0.0.1", "-Atc", q, check=False),
        "secret": lambda q: docker("dst", "exec", "secret", "psql", "-U", "keeper", "-d", "crm", "-h", "127.0.0.1", "-Atc", q, check=False),
    }
    table = {"plain": "t", "lsio": "crm.t", "bitnami": "t", "secret": "t"}
    made = {}
    for name in ask:
        if name == "lsio":  # its first start runs a passing server
            wait("lsio's first start", lambda: "[ls.io-init] done." in docker("dst", "logs", "lsio"), 120)
        wait(name, lambda: ask[name]("select 1") == "1", 120)
        if name == "lsio":
            ask[name]("create database crm")
        wait(f"{name} table", lambda: (ask[name](f"create table if not exists {table[name]}(v int)"), ask[name](f"select count(*) from {table[name]}") == "0")[1], 30)
        ask[name](f"insert into {table[name]} values (41),(1)")
        before = started(name)
        made[name] = back_up(name, include_secrets=False)
        expect(f"{name}: has a dump and never stopped", (made[name]["db_dump_bytes"] > 0, started(name)), (True, before))
        check(f"{name}: its version is known", made[name]["db_version"][:1].isdigit(), made[name]["db_version"])
        if name == "plain":  # its password is also the name of its program, which has to start again
            check("plain: the backup says what to keep", "keep them somewhere: POSTGRES_PASSWORD" in str(made[name].get("warnings")), made[name].get("warnings"))
        text = str(api("dst", "GET", f"/api/backups/{made[name]['archive_name']}/inspect"))
        check(f"{name}: no password is in the backup", not any(p in text for p in ("rootpw", "bitpw1", "s3cret")))
        t = api("dst", "GET", f"/api/backups/{made[name]['archive_name']}/files")
        check(f"{name}: its data folder is known", any(r.get("database") for r in t.get("roots", [])), t.get("roots"))
    for name in ask:
        docker("dst", "rm", "-fv", name)
        docker("dst", "volume", "rm", name)
        if name == "secret":
            on("dst", "rm", "-r", "/srv/names")
        r = restore(made[name]["archive_name"], db_source="dump")
        check(f"{name}: the dump was loaded", r.get("db_imported"), json.dumps(r)[:900])
        if name == "bitnami":  # does not start without its password: the user puts it back
            check("bitnami: says which setting is missing", "POSTGRESQL_PASSWORD" in str(r.get("warnings")), r.get("warnings"))
            docker("dst", "rm", "-f", name)
            run_bitnami()
        # Its settings came back without the password; the database still has it.
        wait(f"restored {name}", lambda: ask[name](f"select sum(v) from {table[name]}") == "42", 90)
        expect(f"{name}: rows and login are back", ask[name](f"select sum(v) from {table[name]}"), "42")


def scenario_connections():
    """Addresses of network cards, links, open ports and volumes with a driver, in place and with a Compose file."""
    reset("dst")
    run_ = lambda name, *a: docker("dst", "run", "-d", "--init", "--name", name, *a)
    look = lambda name: json.loads(docker("dst", "inspect", name))[0]
    docker("dst", "network", "create", "back")
    docker("dst", "network", "create", "-d", "macvlan", "--subnet", "10.77.0.0/24", "lan")
    docker("dst", "volume", "create", "--opt", "type=tmpfs", "--opt", "device=https://me:hush=@nas/films", "--opt", "o=size=20m", "quick")
    run_("db", "--network", "back", "alpine:3.19", "sleep", "infinity")
    run_("old", "alpine:3.19", "sleep", "infinity")
    run_("licence", "--mac-address", "02:42:aa:bb:cc:01", "-P", "--expose", "81", "--link", "old:friend", "alpine:3.19", "sleep", "infinity")
    run_("web", "--network", "name=lan,gw-priority=5", "--expose", "82", "--annotation", "drill=yes",
         "--mount", "type=tmpfs,target=/t,tmpfs-mode=1700", "-v", "quick:/q", "alpine:3.19", "sleep", "infinity")
    docker("dst", "network", "connect", "--link", "db:database", "back", "web")
    docker("dst", "exec", "web", "ping", "-c", "1", "-W", "2", "database")
    cards = lambda name: {k: v["MacAddress"] for k, v in look(name)["NetworkSettings"]["Networks"].items()}
    before = {n: cards(n) for n in ("licence", "web")}
    a, b = back_up("licence"), back_up("web")
    bare = back_up("web", include_secrets=False)["archive_name"]
    said = str(api("dst", "GET", f"/api/backups/{bare}/inspect"))
    check("without secrets the login of a volume is left out too", "https://<your own>" in said and "hush" not in said, said[:300])
    docker("dst", "rm", "-f", "licence", "web")
    docker("dst", "volume", "rm", "quick")

    said = api("dst", "POST", "/api/restore/preflight", {"archive_filename": b["archive_name"]})["preflight"]["issues"]
    how = [i["message"] for i in said if i["code"] == "volume_driver"]
    check("before a restore it says how to keep the volume where it was", len(how) == 1 and how[0].endswith("docker volume create --opt 'device=https://<your own>' --opt o=size=20m --opt type=tmpfs quick") and "hush" not in str(said), said)
    r = restore(a["archive_name"])
    d = look("licence")
    expect("the same card in Docker's own network", cards("licence"), before["licence"])
    check("a port for everything it listens on", d["HostConfig"]["PublishAllPorts"] and d["NetworkSettings"]["Ports"]["81/tcp"], d["NetworkSettings"]["Ports"])
    check("its link in the old way", "old" in docker("dst", "exec", "licence", "cat", "/etc/hosts") and "friend" in docker("dst", "exec", "licence", "cat", "/etc/hosts"))
    r = restore(b["archive_name"])
    d = look("web")
    expect("the same cards in other networks", cards("web"), before["web"])
    expect("its way out", d["NetworkSettings"]["Networks"]["lan"]["GwPriority"], 5)
    check("the name it has for the database", docker("dst", "exec", "web", "ping", "-c", "1", "-W", "2", "database"))
    check("the volume is explained afterwards too", any("https://<your own>. It is now" in w for w in r["warnings"]) and "hush" not in str(r["warnings"]) + str(r["logs"]), r["warnings"])

    # The Compose file says the same, and Compose takes it.
    docker("dst", "rm", "-f", "web")
    on("dst", "sh", "-c", "mkdir -p /srv/web; cat > /srv/web/compose.yml; touch /srv/web/.env", inp=r["compose_yml"].encode())
    docker("dst", "compose", "-f", "/srv/web/compose.yml", "up", "-d")
    d = look("web")
    expect("Compose: the card that others see", d["NetworkSettings"]["Networks"]["lan"]["MacAddress"], before["web"]["lan"])
    expect("Compose: annotations and the way out", (d["HostConfig"]["Annotations"].get("drill"), d["NetworkSettings"]["Networks"]["lan"]["GwPriority"]), ("yes", 5))
    check("Compose: the name for the database", docker("dst", "exec", "web", "ping", "-c", "1", "-W", "2", "database"))
    expect("Compose: rights of the folder in memory", docker("dst", "exec", "web", "stat", "-c", "%a", "/t"), "1700")
    check("Compose: ports for others", "82/tcp" in d["Config"]["ExposedPorts"], d["Config"]["ExposedPorts"])

    # Without the friend it still comes back, and a clone has cards of its own.
    docker("dst", "rm", "-f", "licence", "old")
    r = restore(a["archive_name"])
    check("a link to nobody is only a warning", r["ok"] and any("'old'" in w for w in r["warnings"]), r["warnings"])
    r = api("dst", "POST", "/api/restore/execute?wait=true", {"archive_filename": a["archive_name"], "mode": "sandbox", "target_name": "licence-copy"})
    check("a clone has another card and opens no port", cards("licence-copy") != before["licence"] and not look("licence-copy")["HostConfig"]["PublishAllPorts"], r.get("error"))


def scenario_mongo():
    reset("dst")
    need("dst", "mongo:7")
    sh_ = lambda c, js, *a: docker("dst", "exec", c, "mongosh", "--quiet", *a, "--eval", js, check=False)
    root = ["-u", "root", "-p", "p'a $s", "--authenticationDatabase", "admin"]
    docker("dst", "run", "-d", "--name", "mongo", "-v", "mdb:/data/db", "-e", "MONGO_INITDB_ROOT_USERNAME=root", "-e", "MONGO_INITDB_ROOT_PASSWORD=p'a $s", "mongo:7")
    docker("dst", "run", "-d", "--name", "replica", "-v", "rdb:/data/db", "mongo:7", "--replSet", "rs0", "--bind_ip_all")
    wait("mongo", lambda: sh_("mongo", "db.runCommand({ping:1}).ok", *root) == "1", 90)
    wait("replica", lambda: "ok" in sh_("replica", "try{rs.status()}catch(e){rs.initiate({_id:'rs0',members:[{_id:0,host:'127.0.0.1:27017'}]})}; db.hello().isWritablePrimary ? 'ok' : ''"), 90)
    sh_("mongo", "db=db.getSiblingDB('shop'); db.o.insertMany([...Array(500).keys()].map(i=>({_id:i}))); db.createUser({user:'app',pwd:'x',roles:['read']})", *root)
    sh_("replica", "db.getSiblingDB('shop').o.insertMany([...Array(300).keys()].map(i=>({_id:i})))")
    t1, t2 = started("mongo"), started("replica")
    a = back_up("mongo")
    check("mongo was stopped for its files, and has a dump as well", a["db_dump_bytes"] > 0 and "while it was stopped" in a["db_method"] and started("mongo") != t1 and started("mongo").startswith("running"), a["db_method"])
    check("its version is recorded", a["db_version"].startswith("7.0"), a["db_version"])
    b = back_up("replica")
    check("a replica set is stopped instead", "while it was stopped" in b["db_method"] and started("replica") != t2 and started("replica").startswith("running"), b["db_method"])
    keep = api("dst", "GET", f"/api/backups/{b['archive_name']}/download")
    carry(a["archive_name"])
    api("dst", "POST", f"/api/backups/upload?filename={b['archive_name']}", raw=keep)
    r = restore(a["archive_name"], db_source="dump")
    check("mongo restored from its dump", r.get("ok") and r.get("db_imported"), r.get("error"))
    wait("restored mongo", lambda: sh_("mongo", "db.runCommand({ping:1}).ok", *root) == "1", 60)
    expect("mongo rows", sh_("mongo", "db.getSiblingDB('shop').o.countDocuments()", *root), "500")
    expect("mongo user", sh_("mongo", "db.getSiblingDB('shop').o.countDocuments()", "-u", "app", "-p", "x", "--authenticationDatabase", "shop", "shop"), "500")
    r = restore(b["archive_name"])
    check("replica restored from its files", r.get("ok") and not r.get("db_imported"), r.get("error"))
    wait("restored replica", lambda: sh_("replica", "db.hello().isWritablePrimary") == "true", 60)
    expect("replica rows", sh_("replica", "db.getSiblingDB('shop').o.countDocuments()"), "300")


# Two tables that always agree, in a WAL database, and one with a large transaction in a plain one.
WRITER = """
import sqlite3, time, threading
def run(path, wal, n):
    c = sqlite3.connect(path, isolation_level=None, timeout=60)
    if wal: c.execute('pragma journal_mode=wal')
    for t in 'ab': c.execute(f'create table if not exists {t}(v integer primary key, x text)')
    while True:
        c.execute('begin')
        for _ in range(n):
            c.execute('insert into a(x) values (hex(randomblob(200)))'); c.execute('insert into b(x) values (hex(randomblob(200)))')
        c.execute('commit'); time.sleep(0.002)
threading.Thread(target=run, args=('/data/app.db', True, 5)).start()
threading.Thread(target=run, args=('/data/deep/odd-name', False, 400)).start()
"""
READER = """
import sqlite3, sys
for p in ('/data/app.db', '/data/deep/odd-name'):
    c = sqlite3.connect(p)
    n = [c.execute(f'select count(*) from {t}').fetchone()[0] for t in 'ab']
    print(c.execute('pragma integrity_check').fetchone()[0], n[0] == n[1] and n[0] > 0)
"""


def scenario_small_databases():
    reset("dst")
    for i in ("redis:7-alpine", "influxdb:2-alpine", "python:3.12-alpine"):
        need("dst", i)
    docker("dst", "run", "-d", "--name", "kept", "-v", "kept:/data", "redis:7-alpine", "redis-server", "--requirepass", "s3 cret", "--save", "3600", "1")
    docker("dst", "run", "-d", "--name", "memory", "-v", "memory:/data", "redis:7-alpine", "redis-server", "--save", "")
    docker("dst", "run", "-d", "--name", "influx", "-v", "influx:/var/lib/influxdb2", *sum((["-e", f"DOCKER_INFLUXDB_INIT_{k}"] for k in (
        "MODE=setup", "USERNAME=u", "PASSWORD=password1", "ORG=o", "BUCKET=b", "ADMIN_TOKEN=tok")), []), "influxdb:2-alpine")
    docker("dst", "run", "-d", "--init", "--name", "lite", "-v", "lite:/data", "python:3.12-alpine", "sh", "-c", "mkdir -p /data/deep; echo hi > /data/note; exec python -c \"$0\"", WRITER)
    # Knows a password, but has no server: must not be taken for one.
    docker("dst", "run", "-d", "--init", "--name", "app", "-v", "app:/data", "-e", "POSTGRES_PASSWORD=x", "alpine:3.19", "sleep", "infinity")
    red = lambda c, *a: docker("dst", "exec", "-e", "REDISCLI_AUTH=s3 cret", c, "redis-cli", "--no-auth-warning", *a, check=False)
    inf = lambda *a: docker("dst", "exec", "influx", "influx", *a, "--org", "o", "--token", "tok", check=False)
    wait("redis", lambda: red("kept", "set", "k", "v1") == "OK" and "OK" in red("memory", "set", "k", "v2"))
    wait("influx", lambda: "ERR" not in inf("write", "--bucket", "b", "m,t=a f=42") and "42" in inf("query", 'from(bucket:"b")|>range(start:-1h)'), 90)
    before = {n: started(n) for n in ("kept", "memory", "influx", "lite", "app")}
    done = {n: back_up(n) for n in before}
    expect("only influx was stopped", [n for n in before if started(n) != before[n]], ["influx"])
    check("all run again", all(started(n).startswith("running") for n in before), before)
    check("redis was paused", "while it was paused" in done["kept"]["db_method"] and not done["kept"]["warnings"], done["kept"])
    check("a redis without a file keeps its memory", "v2" in red("memory", "get", "k"))
    check("sqlite was frozen for a moment", "2 SQLite databases: copied during a pause" in done["lite"]["db_method"], done["lite"])
    expect("an app with a database password is no database", (done["app"]["db_type"], done["app"]["db_method"]), ("", ""))
    live = back_up("lite", quiesce="live")
    check("a live copy of sqlite is warned about", "may be damaged" in str(live.get("warnings")), live.get("warnings"))
    check("versions", done["kept"]["db_version"].startswith("7.") and done["influx"]["db_version"].startswith("2."), [d["db_version"] for d in done.values()])
    keep = {n: api("dst", "GET", f"/api/backups/{done[n]['archive_name']}/download") for n in ("influx", "lite")}
    carry(done["kept"]["archive_name"])
    for n, data in keep.items():
        api("dst", "POST", f"/api/backups/upload?filename={done[n]['archive_name']}", raw=data)
    for n in ("kept", "influx"):
        check(f"{n} restored", restore(done[n]["archive_name"]).get("ok"))
    # Started, it would repair or change the files. Unpacked only, they are read as the backup left them.
    x = restore(done["lite"]["archive_name"], start_container=False)
    check("lite restored", x.get("ok"), x.get("error"))
    expect("sqlite databases are sound", docker("dst", "run", "--rm", "-v", "lite:/data", "python:3.12-alpine", "python", "-c", READER, check=False), "ok True\nok True")
    wait("restored redis", lambda: red("kept", "ping") == "PONG")
    expect("redis value", red("kept", "get", "k"), "v1")
    wait("restored influx", lambda: "42" in inf("query", 'from(bucket:"b")|>range(start:-1h)'), 60)
    check("influx value", True)


def scenario_versions():
    """The name of the image is taken by a newer PostgreSQL, whose server does not open the old files."""
    reset("dst")
    need("dst", "postgres:15-alpine")
    need("dst", "postgres:16-alpine")
    docker("dst", "tag", "postgres:15-alpine", "mydb:latest")
    docker("dst", "run", "-d", "--name", "pg", "-v", "pg:/var/lib/postgresql/data", "-e", "POSTGRES_USER=shop", "-e", "POSTGRES_PASSWORD=x", "mydb:latest")
    wait("postgres", lambda: psql("dst", "pg", "create table if not exists t(v int)") == "CREATE TABLE", 60)
    time.sleep(1)
    psql("dst", "pg", "insert into t values (77)")
    a = back_up("pg")
    check("version is in the result", a["db_version"].startswith("15."), a["db_version"])
    b = back_up("pg", include_image="never")
    c = back_up("pg", include_image="never", include_db_dump=False)
    check("a database without its dump is stopped", "while it was stopped" in c["db_method"], c["db_method"])
    data = {x["archive_name"]: api("dst", "GET", f"/api/backups/{x['archive_name']}/download") for x in (b, c)}
    carry(a["archive_name"])
    for n, d in data.items():
        api("dst", "POST", f"/api/backups/upload?filename={n}", raw=d)
    docker("dst", "rmi", "-f", image_id("postgres:15-alpine"))  # with every name it has
    docker("dst", "tag", "postgres:16-alpine", "mydb:latest")
    pf = api("dst", "POST", "/api/restore/preflight", {"archive_filename": a["archive_name"]})["guide"]["databases"][0]
    check("the guide sees both versions", pf["version"].startswith("15.") and pf["here_version"].startswith("16.") and pf["change"] == "refuses", pf)

    def rows(name, major):
        wait(name, lambda: psql("dst", name, "select v from t") == "77", 40)
        expect(f"{name} runs {major}", psql("dst", name, "show server_version").split(".")[0], major)

    x = restore(c["archive_name"], mode="sandbox", target_name="refused")
    check("files alone are refused on the wrong version", not x.get("ok") and "does not open them" in x.get("error", ""), x)
    expect("and nothing was made", docker("dst", "ps", "-aq", "-f", "name=refused") + docker("dst", "volume", "ls", "-q", "-f", "name=refused"), "")
    x = restore(b["archive_name"], mode="sandbox", target_name="bydump")
    check("the dump is used on the wrong version", x.get("ok") and x.get("db_imported"), x)
    rows("bydump", "16")
    x = restore(a["archive_name"])
    check("the saved image wins over the wrong one", x.get("ok") and ":ddd-" in x.get("image", ""), x)
    rows("pg", "15")
    need("dst", "postgres:15-alpine")


def save_job(**fields):
    r = api("dst", "POST", "/api/schedules", {"id": "", "schedule": "0 3 1 1 *", **fields})
    check(f"job is accepted: {fields.get('name')}", r.get("ok"), r)
    return r["schedule"]["id"]


def run_job(sid, wait_for=True):
    j = api("dst", "POST", f"/api/schedules/{sid}/run")
    if wait_for:
        wait("the job", lambda: api("dst", "GET", f"/api/jobs/{j['job_id']}")["job"]["status"] not in ("queued", "running"), 120)
        return api("dst", "GET", f"/api/jobs/{j['job_id']}")["job"]
    return j


def job_state(sid):
    return [x for x in api("dst", "GET", "/api/schedules")["schedules"] if x["id"] == sid][0]


def archives():
    return api("dst", "GET", "/api/backups")["archives"]


def scenario_jobs():
    """Jobs that cover many targets, and the settings of single containers."""
    reset("dst")
    on("dst", "mkdir", "-p", "/srv/blog")
    on("dst", "sh", "-c", "cat > /srv/blog/compose.yml", inp=b"""
name: blog
services:
  web: { image: "alpine:3.19", command: [sleep, infinity], init: true, volumes: ["wdata:/data"] }
  job: { image: "alpine:3.19", command: [sleep, infinity], init: true, volumes: ["jdata:/data"] }
volumes: { wdata: {}, jdata: {} }
""")
    docker("dst", "compose", "-f", "/srv/blog/compose.yml", "up", "-d")
    for n in ("wiki", "notes"):
        docker("dst", "run", "-d", "--init", "--name", n, "-v", f"{n}:/data", "-v", f"{n}-cache:/cache", "alpine:3.19", "sleep", "infinity")
        docker("dst", "exec", n, "sh", "-c", f"head -c 60000000 /dev/urandom > /data/big; echo {n} > /cache/x")

    r = api("dst", "POST", "/api/container-settings", {"target": "container:wiki", "quiesce_mode": "stop", "exclude": ["/cache"]})
    check("settings of a container are saved", r.get("ok"), r)
    since = docker("dst", "inspect", "-f", "{{.State.StartedAt}}", "wiki")
    everything = save_job(name="Everything", target_kind="all", skip=["container:notes"], keep_last=1)
    j = run_job(everything)
    check("the job for everything is complete", j["status"] == "done", j)
    expect("it covers what is not skipped, and not DDD", sorted((a["kind"], a["target_name"]) for a in archives()), [("container", "wiki"), ("stack", "blog")])
    check("the container's own settings were followed", docker("dst", "inspect", "-f", "{{.State.StartedAt}}", "wiki") != since)
    mine = [a["filename"] for a in archives() if a["target_name"] == "wiki"][0]
    roots = {e["path"] for e in api("dst", "GET", f"/api/backups/{mine}/inspect")["scan"]["entries"]}
    check("its cache is left out", "data/volumes/data" in roots and "data/volumes/cache" not in roots, sorted(roots))
    expect("and the catalog says so", api("dst", "GET", "/api/backups")["scopes"][mine], "custom")
    j = run_job(everything)
    expect("one archive of each is kept", len(archives()), 2)

    some = save_job(name="Some", target_kind="list", targets=["container:notes", "container:gone"])
    j = run_job(some)
    check("one missing target does not stop the rest", any(a["target_name"] == "notes" for a in archives()), archives())
    s = job_state(some)
    check("but the job reports it", s["last_status"] == "partial" and "gone" in s["last_error"], s)

    # Two jobs at once take turns, and their workers give way to other containers.
    api("dst", "POST", "/api/container-settings", {"target": "container:wiki"})
    a, b = save_job(name="A", target_kind="container", target_name="wiki"), save_job(name="B", target_kind="container", target_name="notes")
    ja, jb = run_job(a, False), run_job(b, False)
    check("a job that is under way is not queued twice", "already" in api("dst", "POST", f"/api/schedules/{b}/run").get("error", ""))
    seen, shares = 0, set()
    for _ in range(200):
        # Looked at in one go: a worker is gone within a blink.
        out = on("dst", "sh", "-c", "docker ps -q --filter label=ddd.worker | xargs -r docker inspect -f '{{.HostConfig.CpuShares}}'", check=False).split()
        seen = max(seen, len(out))
        shares.update(x for x in out if x.isdigit())
        if api("dst", "GET", f"/api/jobs/{jb['job_id']}")["job"]["status"] == "done":
            break
        time.sleep(0.05)
    expect("they take turns", seen, 1)
    check("with a low share of the processor", "128" in shares, shares)
    for x in (everything, some, a, b):
        api("dst", "DELETE", f"/api/schedules/{x}")


STATE = r"""cd /data && find . -type f -print0 | sort -z | xargs -0 sha256sum; find . | sort | while IFS= read -r f; do stat -c '%n %u %g %a %Y %F %N' "$f"; done"""


def fetch(*names):
    return {n: api("dst", "GET", f"/api/backups/{n}/download") for n in names}


def put(name, data):
    up = api("dst", "POST", f"/api/backups/upload?filename={name}", raw=data)
    if not up.get("ok"):
        raise RuntimeError(f"upload failed: {up}")


def settle_files():
    """What changed in the minute before a full backup is copied again, so let the files get older than that."""
    time.sleep(63)


def scenario_changes():
    """A job that only saves what changed, over a container with an image of its own."""
    reset("dst")
    docker("dst", "rmi", "-f", "made-here:2", check=False)
    build("made-here:2", "kept")
    docker("dst", "run", "-d", "--init", "--name", "notes", "-v", "notes:/data", "made-here:2")
    inside = lambda text: docker("dst", "exec", "notes", "sh", "-c", text)
    inside("cd /data; head -c 20000000 /dev/urandom > big; mkdir -p a/b c; for i in $(seq 300); do echo file $i > a/b/$i; done; "
           "echo one > edited; echo two > deleted; echo x > c/x; ln -s big link; chown -R 12:34 a; chmod 750 a/b")
    settle_files()
    daily = save_job(name="Daily", target_kind="container", target_name="notes", style="changes", keep_last=1)
    j = run_job(daily)
    check("the first run is a full backup and says so", j["status"] == "done" and "no full backup" in j["result_json"], j)
    full = archives()[0]["filename"]
    check("with a plain name", "~" not in full, full)

    inside("cd /data; touch -r edited /tmp/t; echo ONE > edited; touch -r /tmp/t edited; rm deleted; mv c d; echo new > a/new; chmod 600 a/b/7; rm link; ln -s edited link")
    run_job(daily)
    small = [a for a in archives() if a["base"]]
    check("the second one holds only the changes", len(small) == 1 and small[0]["base"] == full and small[0]["size_bytes"] < 200000, archives())
    first_small = small[0]["filename"]
    inside("echo three > /data/later; rm /data/a/b/9; mkdir /data/empty")
    j = run_job(daily)
    res = json.loads(j["result_json"])
    names = sorted(a["filename"] for a in archives())
    check("the next one replaces it, and the full one stays", len(names) == 2 and full in names and first_small not in names, names)
    small = [n for n in names if n != full][0]
    check("the result counts what stayed in the full one", res["base_files"] >= 298 and res["base_bytes"] > 19000000 and res["status"] == "complete", res)
    check("the image is not saved again", res["image_saved"] == "" and not res["warnings"], res)
    r = api("dst", "DELETE", f"/api/backups/{full}")
    check("the full one cannot be deleted by itself", not r.get("ok") and r.get("needed_by") == [small], r)
    s = api("dst", "GET", f"/api/backups/{small}/inspect")["scan"]
    check("inspecting checks both", s["ok"] and s["base_archive"] == full and s["base_files"] == res["base_files"], {k: v for k, v in s.items() if k != "entries"})

    want = inside(STATE)
    files = fetch(full, small)
    reset("dst")
    docker("dst", "rmi", "-f", "made-here:2")
    put(small, files[small])
    r = restore(small)
    check("alone it is refused, by name", not r.get("ok") and full in r.get("error", ""), r)
    p = api("dst", "POST", "/api/restore/preflight", {"archive_filename": small})
    check("and the preview says so too", not p["verify"]["ok"] and full in p["verify"]["error"], p["verify"].get("error"))
    expect("nothing was created", docker("dst", "volume", "ls", "-q", "-f", "name=notes") + docker("dst", "ps", "-aq", "-f", "name=notes"), "")
    put(full, files[small])
    r = restore(small)
    check("a wrong file in its place is refused", not r.get("ok") and "cannot be used" in r.get("error", ""), r)
    expect("still nothing was created", docker("dst", "volume", "ls", "-q", "-f", "name=notes"), "")
    api("dst", "DELETE", f"/api/backups/{full}?dependents=1")
    expect("both are deleted when asked to", archives(), [])
    put(full, files[full])
    put(small, files[small])
    r = restore(small)
    check("both together restore", r.get("ok"), r)
    expect("every file, owner, mode, time and link is as it was", docker("dst", "exec", "notes", "sh", "-c", STATE), want)
    expect("the image came from the full one", docker("dst", "exec", "notes", "cat", "/made-here"), "kept")
    left = [f for f in docker("dst", "run", "--rm", "-v", "ddd_backups:/b", "alpine:3.19", "ls", "-A", "/b").split("\n") if f not in (".ddd", ".ddd-mount-ok") and f not in files]
    expect("no leftovers in the backup folder", left, [])


GROW = """
name: grow
services:
  db:
    image: postgres:15-alpine
    environment: { POSTGRES_USER: shop, POSTGRES_DB: shop, POSTGRES_PASSWORD: pw }
    volumes: [ "gdb:/var/lib/postgresql/data" ]
    healthcheck: { test: ["CMD-SHELL", "pg_isready -U shop -h 127.0.0.1"], interval: 1s, timeout: 3s, retries: 60 }
  web: { image: "alpine:3.19", command: [sleep, infinity], init: true, volumes: ["gweb:/data"] }
"""


def scenario_changes_stack():
    """The same for a stack with a database, and with a service that is newer than the full backup."""
    reset("dst")
    on("dst", "mkdir", "-p", "/srv/shop")
    write = lambda text: on("dst", "sh", "-c", "cat > /srv/shop/grow.yml", inp=text.encode())
    up = lambda: docker("dst", "compose", "-f", "/srv/shop/grow.yml", "up", "-d", "--wait")
    write(GROW + "volumes: { gdb: {}, gweb: {} }\n")
    up()
    psql("dst", "grow-db-1", "create table t(v text); insert into t values ('old')")
    docker("dst", "exec", "grow-web-1", "sh", "-c", "head -c 5000000 /dev/urandom > /data/big; echo old > /data/x")
    settle_files()
    ask = lambda **o: api("dst", "POST", "/api/backup/stack?sync=1", {"stack": "grow", "containers": docker("dst", "ps", "--format", "{{.Names}}", "-f", "label=com.docker.compose.project=grow").split(), **o})
    full = ask()
    check("full backup of the stack", full.get("status") == "complete", json.dumps(full)[:900])
    psql("dst", "grow-db-1", "insert into t values ('new')")
    psql("dst", "grow-db-1", "alter system set work_mem = '7MB'")
    docker("dst", "exec", "grow-web-1", "sh", "-c", "echo new > /data/x")
    write(GROW + "  extra: { image: 'alpine:3.19', command: [sleep, infinity], init: true, volumes: ['gx:/data'] }\nvolumes: { gdb: {}, gweb: {}, gx: {} }\n")
    up()
    docker("dst", "exec", "grow-extra-1", "sh", "-c", "echo extra > /data/e")
    small = ask(style="changes")
    parts = {c["container_name"]: c for c in small.get("containers", [])}
    check("small backup of the stack", small.get("status") == "complete" and small.get("base") == full["archive_name"], json.dumps(small)[:1500])
    check("it is much smaller", small["compressed_bytes"] * 10 < full["compressed_bytes"], (small["compressed_bytes"], full["compressed_bytes"]))
    check("the database is in it as a dump", parts["grow-db-1"]["db_method"].endswith(": dump"), parts["grow-db-1"])
    check("the new service is in it whole", parts["grow-extra-1"]["base"] == "" and parts["grow-web-1"]["base"] != "", parts["grow-extra-1"])
    s = api("dst", "GET", f"/api/backups/{small['archive_name']}/inspect")["scan"]
    check("inspecting checks both bundles", s["ok"] and s["base_archive"] == full["archive_name"], s.get("error"))

    files = fetch(full["archive_name"], small["archive_name"])
    reset("dst")
    put(small["archive_name"], files[small["archive_name"]])
    ask = lambda **o: api("dst", "POST", "/api/restore/stack/execute?sync=1", {"archive_filename": small["archive_name"], "mode": "direct", "target_suffix": "", **o})
    r = ask()
    check("without the full bundle it is refused", not r.get("ok") and full["archive_name"] in r.get("error", ""), r.get("error"))
    expect("nothing was created", docker("dst", "volume", "ls", "-q", "-f", "name=grow"), "")
    put(full["archive_name"], files[full["archive_name"]])
    p = api("dst", "POST", "/api/restore/stack/preflight", {"archive_filename": small["archive_name"]})
    check("the preview finds everything", p.get("ok") and p.get("all_verified") and p.get("checked_now"), json.dumps(p)[:900])
    q = api("dst", "POST", "/api/restore/stack/preflight", {"archive_filename": small["archive_name"]})
    same = lambda x: {k: v for k, v in x.items() if k not in ("checked_now", "checked_epoch")}
    check("the next preview says the same without reading it all again", q.get("checked_now") is False and same(q) == same(p), json.dumps(q)[:900])
    r = ask(mode="sandbox", target_suffix="-restored", db_source="files")
    check("there are no database files to restore from", not r.get("ok") and "only as a dump" in r.get("error", ""), r.get("error"))
    reset_names = docker("dst", "ps", "-aq", "-f", "name=-restored").split()
    if reset_names:
        docker("dst", "rm", "-fv", *reset_names)
    r = ask()
    show(r)
    check("both together restore the stack", r.get("ok"), r.get("error"))
    wait("postgres", lambda: psql("dst", "grow-db-1", "select 1") == "1", 60)
    expect("the database is as it was last", psql("dst", "grow-db-1", "select string_agg(v, ',' order by v desc) from t"), "old,new")
    expect("with its changed setting", psql("dst", "grow-db-1", "show work_mem"), "7MB")
    expect("changed file", docker("dst", "exec", "grow-web-1", "cat", "/data/x"), "new")
    expect("unchanged file", docker("dst", "exec", "grow-web-1", "sh", "-c", "wc -c < /data/big"), "5000000")
    expect("new service", docker("dst", "exec", "grow-extra-1", "cat", "/data/e"), "extra")


def scenario_ages():
    """A job that keeps fewer backups, the older they get, with small ones among them."""
    reset("dst")
    docker("dst", "run", "-d", "--init", "--name", "notes", "-v", "notes:/data", "alpine:3.19", "sleep", "infinity")
    rule = dict(name="Aging", target_kind="container", target_name="notes", keep_last=1, keep_daily=3, keep_monthly=3, retries=0)
    sid = save_job(**rule)
    expect("the first run", run_job(sid)["status"], "done")
    seed = archives()[0]["filename"]
    # As if it had run each night for 80 days: full on the 1st day of each ten, small in between
    now = int(time.time())
    names, notes = {}, {}
    base = 0
    for d in range(80, 0, -1):
        t = now - d * 86400
        if d % 10 == 0:
            base = t
        names[d] = f"notes_{t}.tar.gz" if t == base else f"notes_{t}~{base}.tar.gz"
    script = "cd /b\n" + "".join(f"cp {seed} '{n}'; touch -d @{now - d * 86400} '{n}'\n" for d, n in names.items())
    docker("dst", "run", "-i", "--rm", "-v", "ddd_backups:/b", "alpine:3.19", "sh", "-e", inp=script.encode())
    for f, v in (("scopes.json", "full"), ("made_by.json", sid)):
        rows = json.dumps([{"filename": n, "scope": v} for n in [seed, *names.values()]])
        docker("dst", "run", "-i", "--rm", "-v", "ddd_backups:/b", "alpine:3.19", "sh", "-c", f"cat > /b/.ddd/{f}", inp=rows.encode())
    docker("dst", "restart", "-t", "0", "ddd")
    wait("DDD", lambda: len(archives()) == 81)
    put("notes_1600000000.tar.gz", b"by hand")
    expect("the job runs again", run_job(sid)["status"], "done")
    left = {a["filename"] for a in archives()}
    day = lambda t: time.strftime("%Y-%m-%d", time.gmtime(t))
    month = lambda t: day(t)[:7]
    newest = max((a for a in archives()), key=lambda a: a["modified_epoch"])["modified_epoch"]
    want, days, months = set(), {day(newest)}, {month(newest)}
    for d in [0, *sorted(names)]:
        t, n = now - d * 86400, names.get(d, seed)
        a, b = day(t) not in days and len(days) < 3, month(t) not in months and len(months) < 3
        if a:
            days.add(day(t))
        if b:
            months.add(month(t))
        if a or b:
            want.add(n)
    bases = {f"notes_{n.split('~')[1]}" for n in want if "~" in n}
    ours = {n for n in left if n in names.values() or n == seed}
    expect("one for each of 3 days and 3 months stays", sorted(ours - bases), sorted(want - bases))
    check("and the full ones they need", bases <= left, sorted(bases - left))
    check("a backup of somebody else stays", "notes_1600000000.tar.gz" in left)
    r = api("dst", "POST", "/api/schedules", {**rule, "id": "", "keep_daily": -1, "schedule": "24h"})
    check("nonsense is refused", not r.get("ok"), r)
    r = api("dst", "POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "ddd_create_schedule", "arguments": {"target_kind": "all", "schedule": "24h", "keep_last": 0, "keep_weekly": 4}}})
    made = api("dst", "GET", "/api/schedules")["schedules"][-1]
    expect("an agent can set it too", (made["keep_last"], made["keep_daily"], made["keep_weekly"]), (0, 0, 4))


def scenario_mcp():
    """Backups that an agent makes are shown like all others, from the server and from `ddd mcp` beside it."""
    reset("dst")
    docker("dst", "run", "-d", "--init", "--name", "note", "-v", "note:/data", "alpine:3.19", "sleep", "infinity")
    docker("dst", "exec", "note", "sh", "-c", "seq 1 300000 > /data/text")
    call = lambda level=None: json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "ddd_backup_container", "arguments": {
        "container": "note", **({"compression_level": level} if level else {})}}}).encode()
    said = lambda r: json.loads(r["result"]["content"][0]["text"])
    settings = api("dst", "GET", "/api/settings")["settings"]
    check("settings are saved", api("dst", "POST", "/api/settings", {**settings, "default_compression_level": 1}).get("ok"))
    a = said(api("dst", "POST", "/mcp", raw=call()))
    b = said(api("dst", "POST", "/mcp", raw=call(9)))
    check("the saved compression level is followed", a["compressed_bytes"] > b["compressed_bytes"] > 0, (a, b))
    c = said(json.loads(docker("dst", "exec", "-i", "ddd", "/ddd", "mcp", inp=call() + b"\n")))
    names = [x["archive_name"] for x in (a, b, c)]
    seen = api("dst", "GET", "/api/backups")
    expect("all three are known to be verified", [seen["verified"].get(n) for n in names], [True] * 3)
    expect("and to be full ones", [seen["scopes"].get(n) for n in names], ["full"] * 3)
    expect("all three are in the history", [h["archive_name"] for h in api("dst", "GET", "/api/history")["history"]], names)


def scenario_retries():
    """What fails in a job that ran by itself is tried again, and nothing else."""
    reset("dst")
    run_box = lambda n: docker("dst", "run", "-d", "--init", "--name", n, "-v", f"{n}:/data", "alpine:3.19", "sleep", "infinity")
    run_box("note")
    sid = save_job(name="Often", target_kind="list", targets=["container:note", "container:late"], schedule="24h")
    wait("the first try", lambda: job_state(sid)["last_status"] not in ("", "queued"), 90)
    s = job_state(sid)
    check("it is to be tried again", s["last_status"] == "retrying" and "late" in s["retry_error"] and s["retry_targets"] == ["container:late"], s)
    expect("nobody is alarmed yet", api("dst", "GET", "/api/health")["backups_ok"], True)
    expect("the other one is saved", [a["target_name"] for a in archives()], ["note"])
    # The wait is minutes long, so set the clock of the job forward. This also shows that a restart does not forget it.
    run_box("late")
    docker("dst", "kill", "ddd")
    docker("dst", "run", "--rm", "-v", "ddd_backups:/b", "alpine:3.19", "sh", "-c",
           "f=$(find /b -name schedules.json) && sed -i -E 's/\"retry_at\": *[0-9]+/\"retry_at\":1/' $f")
    docker("dst", "start", "ddd")
    wait("the second try", lambda: job_state(sid)["last_status"] not in ("retrying", "queued"), 90)
    s = job_state(sid)
    check("the second try makes the job complete", s["last_status"] == "complete" and not s["last_error"] and s["last_success_epoch"], s)
    expect("only what was missing was backed up again", sorted(a["target_name"] for a in archives()), ["late", "note"])


def scenario_failed_dump():
    """A dump that cannot be loaded into a volume with an older database must not cost that database."""
    reset("dst")
    run_db = lambda name, where: docker("dst", "run", "-d", "--name", name, "-v", f"{where}:/var/lib/postgresql/data", "-e", "POSTGRES_USER=shop", "-e", "POSTGRES_PASSWORD=x", "postgres:15-alpine")
    run_maria = lambda: docker("dst", "run", "-d", "--name", "my", "-v", "mydata:/var/lib/mysql", "-e", "MARIADB_ROOT_PASSWORD=x", "-e", "MARIADB_DATABASE=crm", "mariadb:10.11")
    my = lambda q: docker("dst", "exec", "my", "mariadb", "-uroot", "-px", "crm", "-Ne", q, check=False)
    inside = lambda vol: docker("dst", "run", "--rm", "-v", f"{vol}:/v", "alpine:3.19", "sh", "-c", "stat -c '%a %u' /v; ls -A /v | grep '^[.]ddd'", check=False)
    run_db("pg", "pgdata")
    run_db("inhost", "/srv/restored/pg")
    run_maria()
    for n in ("pg", "inhost"):
        wait(n, lambda: psql("dst", n, "create table if not exists t(v text)") == "CREATE TABLE")
        psql("dst", n, "insert into t values ('saved')")
    wait("my", lambda: my("create table if not exists t(v text); select 1") == "1")
    my("insert into t values ('saved')")
    good = {n: back_up(n)["archive_name"] for n in ("pg", "inhost", "my")}
    # A function from a library that only this container has: the dump is fine, but no other server can load it.
    docker("dst", "exec", "pg", "sh", "-c", 'd=$(pg_config --pkglibdir) && cp "$d/plpgsql.so" "$d/mine.so"')
    psql("dst", "pg", "create function mine() returns language_handler as '$libdir/mine', 'plpgsql_call_handler' language c")
    broken = back_up("pg")["archive_name"]
    psql("dst", "pg", "drop function mine(); insert into t values ('later')")
    psql("dst", "inhost", "insert into t values ('later')")
    my("insert into t values ('later')")
    docker("dst", "stop", "pg", "inhost", "my")
    docker("dst", "rm", "pg", "inhost", "my")
    before = inside("pgdata")

    r = api("dst", "POST", "/api/restore/execute?sync=1", {"archive_filename": broken, "mode": "direct", "db_source": "dump"})
    check("the dump cannot be loaded, and the old files are put back", not r.get("ok") and "mine" in r.get("error", "") and "old files were put back" in r["error"], r.get("error"))
    expect("the folder is as it was", inside("pgdata"), before)
    run_db("pg", "pgdata")
    wait("the old database", lambda: psql("dst", "pg", "select 1") == "1")
    expect("the old database has all it had", psql("dst", "pg", "select string_agg(v, ',') from t"), "saved,later")
    docker("dst", "stop", "pg")
    docker("dst", "rm", "pg")

    for n, a in good.items():
        r = restore(a, db_source="dump", **({"replace_folders": True} if n == "inhost" else {}))
        check(f"{n}: a good dump replaces the old database", r.get("ok") and r.get("db_imported"), r.get("error"))
    for n in ("pg", "inhost"):
        wait(n, lambda: psql("dst", n, "select 1") == "1")
        expect(f"{n}: only what was saved", psql("dst", n, "select string_agg(v, ',') from t"), "saved")
    wait("my", lambda: my("select 1") == "1")
    expect("my: only what was saved", my("select v from t"), "saved")
    expect("nothing is left over in the volume", inside("pgdata"), before)
    expect("or in the folder", inside("/srv/restored/pg"), before)
    check("or in the other volume", ".ddd" not in inside("mydata"), inside("mydata"))
    docker("dst", "restart", "pg", "inhost", "my")
    wait("all three after a restart", lambda: psql("dst", "pg", "select 1") == psql("dst", "inhost", "select 1") == my("select 1") == "1")


def scenario_unmounted():
    """The drive with the backups is not there after a restart, and comes back later."""
    reset("dst")
    docker("dst", "rm", "-f", "ddd")
    on("dst", "sh", "-c", "umount /srv/nas 2>/dev/null; rm -rf /srv/drive; mkdir -p /srv/nas /srv/drive; mount --bind /srv/drive /srv/nas")
    docker("dst", "run", "-d", "--name", "ddd", "-p", "8080:8080", "-v", "/var/run/docker.sock:/var/run/docker.sock", "-v", "/srv/nas:/backups", "-e", "DDD_AUTH=off", "ddd:drill")
    docker("dst", "run", "-d", "--init", "--name", "note", "-v", "note:/data", "alpine:3.19", "sleep", "infinity")
    up = lambda: wait("DDD", lambda: api("dst", "GET", "/api/health").get("ok"))
    up()
    sid = save_job(name="Nightly", target_kind="all")
    expect("backups work", run_job(sid)["status"], "done")
    expect("all is well", api("dst", "GET", "/api/health")["backups_ok"], True)
    docker("dst", "kill", "ddd")
    on("dst", "umount", "/srv/nas")
    docker("dst", "start", "ddd")
    up()
    h = api("dst", "GET", "/api/health")
    check("DDD says that the drive is missing", not h["backups_ok"] and "not mounted" in h["problems"][0], h)
    r = api("dst", "POST", "/api/backup/container?sync=1", {"container": "note"})
    check("and makes no backup", not r.get("ok") and "not mounted" in r.get("error", ""), r)
    check("or job", not api("dst", "POST", "/api/schedules", {"id": "", "schedule": "6h", "target_kind": "all"}).get("ok"))
    expect("nothing is on the computer's own disk", on("dst", "find", "/srv/nas", "-type", "f"), "")
    docker("dst", "kill", "ddd")
    on("dst", "mount", "--bind", "/srv/drive", "/srv/nas")
    docker("dst", "start", "ddd")
    up()
    expect("with the drive it goes on", api("dst", "GET", "/api/health")["backups_ok"], True)
    expect("its jobs are still there", [s["name"] for s in api("dst", "GET", "/api/schedules")["schedules"]], ["Nightly"])
    check("and backs up again", api("dst", "POST", "/api/backup/container?sync=1", {"container": "note"}).get("ok"))
    docker("dst", "rm", "-f", "ddd")
    on("dst", "umount", "/srv/nas")

    # Nobody mounted anything: a file with settings would only seem to be loaded.
    empty = json.dumps({"ddd_config": 1, "jobs": []}).encode()
    for words in (["config", "import", "-"], ["config", "export"], ["list"], ["backup", "note"]):
        said = sh("docker", "exec", "-i", f"ddd-drill-{real('dst')}", "sh", "-c", f"docker run -i --rm -v /var/run/docker.sock:/var/run/docker.sock ddd:drill {' '.join(words)} 2>&1; echo code $?", inp=empty)
        check(f"'{' '.join(words)}' without a backup folder says so", "No backup folder is mounted" in said and "code 1" in said, said)


def scenario_beside():
    """A clone next to the running original, on the original's own host, must not touch or join it."""
    before = docker("src", "inspect", "-f", "{{.Id}} {{.State.StartedAt}}", "shop-web-1", "shop-db-1")
    boots = docker("src", "exec", "shop-web-1", "sh", "-c", "wc -l < /data/boots")
    r = api("src", "POST", "/api/restore/stack/execute?sync=1", {"archive_filename": ARCHIVES["stack"], "mode": "sandbox"})
    check("clone beside the original", r.get("ok"), r.get("error"))
    show(r)
    check_app("src", "shop-web-1-restored", "shop-reader-1-restored")
    expect("original was not touched", docker("src", "inspect", "-f", "{{.Id}} {{.State.StartedAt}}", "shop-web-1", "shop-db-1"), before)
    expect("original's volume was not touched", docker("src", "exec", "shop-web-1", "sh", "-c", "wc -l < /data/boots"), boots)
    nets = lambda c: set(json.loads(docker("src", "inspect", c))[0]["NetworkSettings"]["Networks"])
    expect("no common network", nets("shop-web-1") & nets("shop-web-1-restored"), set())
    r = api("src", "POST", "/api/restore/stack/execute?sync=1", {"archive_filename": ARCHIVES["stack"], "mode": "direct"})
    check("in-place restore over a running stack is refused", not r.get("ok") and "RUNNING" in r.get("error", ""), r.get("error"))
    r = api("src", "POST", "/api/restore/stack/execute?sync=1", {"archive_filename": ARCHIVES["stack"], "mode": "compose", "target_suffix": ""})
    check("export into live volumes is refused", not r.get("ok") and "RUNNING" in r.get("error", ""), r.get("error"))
    expect("original still runs", docker("src", "inspect", "-f", "{{.Id}} {{.State.StartedAt}}", "shop-web-1", "shop-db-1"), before)


def scenario_db_choice():
    for kind, source, dump in (("single", "files", False), ("paused", "dump", True), ("redacted", "auto", True)):
        reset("dst")
        transfer(ARCHIVES[kind])
        r = api("dst", "POST", "/api/restore/execute?sync=1", {"archive_filename": ARCHIVES[kind], "mode": "direct", "db_source": source})
        check(f"{kind} archive with db_source {source}", r.get("ok"), r.get("error"))
        show(r)
        say("        notes:", r.get("warnings"), r.get("db_import_message"))
        expect("chosen source was used", r.get("db_imported"), dump)
        check_pg("dst", "shop-db-1")
        # Over TCP the password counts, so the real one must be back.
        env = ["-e", f"PGPASSWORD={PG_PASSWORD}"]
        ip = docker("dst", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", "shop-db-1")
        expect("original password works", docker("dst", "exec", *env, "shop-db-1", "psql", "-h", ip, "-U", "shop", "-Atc", "select 1", check=False), "1")


WORLD = r"""
import http.server, json, os, ssl, sys, threading
seen, fail = [], [0]
class H(http.server.BaseHTTPRequestHandler):
    def do(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        if self.path == "/seen":
            return self.answer(200, json.dumps(seen))
        if self.path.startswith("/fail/"):
            fail[0] = int(self.path[6:])
            return self.answer(200, "")
        if fail[0]:
            fail[0] -= 1
            return self.answer(503, "")
        if self.path == "/moved":
            self.send_response(301); self.send_header("Location", "https://world:8443/x"); self.send_header("Content-Length", "0"); self.end_headers(); return
        seen.append([self.command, self.path, self.headers.get("Authorization"), body])
        self.answer(401 if self.path == "/locked" and self.headers.get("Authorization") != "Bearer tk" else 200, "ok")
    def answer(self, code, text):
        self.send_response(code); self.send_header("Content-Length", str(len(text))); self.end_headers(); self.wfile.write(text.encode())
    do_GET = do_POST = do
    def log_message(self, *a): pass
def serve(port, cert=None, old=False):
    s = http.server.ThreadingHTTPServer(("", port), H)
    if cert:
        c = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        c.load_cert_chain(f"/certs/{cert}.crt", f"/certs/{cert}.key")
        if old: c.maximum_version = ssl.TLSVersion.TLSv1_2
        s.socket = c.wrap_socket(s.socket, server_side=True, do_handshake_on_connect=False)
    threading.Thread(target=s.serve_forever).start()
serve(8000); serve(8443, "good"); serve(8444, "other"); serve(8445, "expired"); serve(8446, "stranger"); serve(8447, "good", True)
"""


def make_certs():
    """An authority of our own, and certificates that are good, for another name, expired, or signed by a stranger."""
    on("dst", "sh", "-c", r"""
set -e; rm -rf /srv/certs; mkdir -p /srv/certs; cd /srv/certs
for ca in ca strange; do openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -keyout $ca.key -out $ca.crt -days 30 -subj "/CN=$ca authority" -addext basicConstraints=critical,CA:TRUE -addext keyUsage=critical,keyCertSign 2>/dev/null; done
leaf() { # file, name, authority, dates
  openssl req -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -keyout $1.key -out $1.csr -subj "/CN=$2" 2>/dev/null
  printf "subjectAltName=DNS:$2
basicConstraints=CA:FALSE
keyUsage=digitalSignature
extendedKeyUsage=serverAuth
" > $1.ext
  openssl x509 -req -in $1.csr -CA $3.crt -CAkey $3.key -CAcreateserial -extfile $1.ext -out $1.crt $4 2>/dev/null
}
leaf good world ca "-days 20"; leaf other elsewhere ca "-days 20"; leaf stranger world strange "-days 20"
leaf expired world ca "-not_before 20200101000000Z -not_after 20210101000000Z"
chmod 644 *.key""")


def ddd_with(*args):
    """DDD on the host of this scenario once more, with further arguments for docker run."""
    docker("dst", "rm", "-f", "ddd", check=False)
    docker("dst", "run", "-d", "--name", "ddd", "-p", "8080:8080", "-v", "/var/run/docker.sock:/var/run/docker.sock", "-v", "ddd_backups:/backups", "-e", "DDD_AUTH=off", *args, "ddd:drill")
    wait("DDD", lambda: api("dst", "GET", "/api/health").get("ok"))


def scenario_messages():
    """Messages and heartbeats over https, and servers that are not who they say they are."""
    reset("dst")
    need("dst", "python:3.12-alpine")
    make_certs()
    docker("dst", "network", "create", "lan")
    docker("dst", "run", "-d", "--name", "world", "--network", "lan", "-v", "/srv/certs:/certs:ro", "python:3.12-alpine", "python", "-c", WORLD)
    docker("dst", "run", "-d", "--init", "--name", "note", "-v", "note:/data", "alpine:3.19", "sleep", "infinity")
    ask = lambda path: docker("dst", "exec", "world", "wget", "-qO-", f"http://127.0.0.1:8000{path}")
    seen = lambda: json.loads(ask("/seen"))
    wait("the servers", lambda: seen() == [], 20)
    settings = lambda **f: api("dst", "POST", "/api/settings", f)
    test = lambda url, **f: settings(notify_url=url, **f) and api("dst", "POST", "/api/settings/test-notify")

    ddd_with("--network", "lan")
    r = test("https://world:8443/x")
    check("an unknown authority is refused", not r["ok"] and "DDD_CA_FILE" in r["error"], r)
    ddd_with("--network", "lan", "-v", "/srv/certs/ca.crt:/ca.crt:ro", "-e", "DDD_CA_FILE=/ca.crt")
    r = test("https://world:8443/x")
    check("with DDD_CA_FILE it is known", r["ok"], r)
    for port, name, word in ((8444, "a certificate for another name", "another name"), (8445, "an expired one", "expired"), (8446, "one of a stranger", "authority"), (8447, "a server with only TLS 1.2", "TLS 1.3")):
        r = test(f"https://world:{port}/x")
        check(f"{name} is refused", not r["ok"] and word in r["error"], r)
    expect("none of them heard anything", len(seen()), 1)
    r = test("https://world:8443/moved")
    check("a server that has moved is named", "https://world:8443." in r["error"] and "8443/x" not in r["error"], r)
    r = test("https://world:8443/locked")
    check("a missing login is noticed", "login" in r["error"], r)
    r = test("https://world:8443/locked", notify_auth="tk")
    check("the login is sent", r["ok"], r)
    expect("and never shown again", api("dst", "GET", "/api/settings")["settings"]["notify_auth"], "********")
    r = settings(notify_auth="********", notify_url="https://world:8443/locked", notify_on="all")
    check("saving what is shown keeps it", api("dst", "POST", "/api/settings/test-notify")["ok"], r)

    # From the command line, which nobody should be able to read the address from
    def ddd(*args, inp=None):
        p = subprocess.run(["docker", "exec", "-i", f"ddd-drill-{real('dst')}", "docker", "exec", "-i", "ddd", "/ddd", *args], input=inp or "", capture_output=True, text=True, encoding="utf-8")
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    code, out, err = ddd("alerts", "off")
    check("ddd alerts off forgets the address", code == 0 and api("dst", "GET", "/api/settings")["settings"]["notify_url"] == "", (code, out, err))
    check("then there is no test message", ddd("alerts", "test")[0] == 1)
    code, out, err = ddd("alerts", "set", "--url", "-", "--login", "-", "--on", "problems", inp="https://world:8443/locked\ntk\n")
    check("ddd alerts set reads address and login, and repeats neither", code == 0 and "world gets a message" in out and "locked" not in out + err and "tk" not in out + err, (code, out, err))
    n = len(seen())
    code, out, err = ddd("alerts", "test")
    check("ddd alerts test sends a message", code == 0 and [x[1] for x in seen()[n:]] == ["/locked"], (code, out, err, seen()[n:]))
    settings(notify_on="all")

    n = len(seen())
    # Give the outbox loop time to send /start before the empty container finishes backing up (otherwise /ok supersedes it).
    api("dst", "POST", "/api/container-settings", {"target": "container:note", "pre_exec": "sleep 2"})
    sid = save_job(name="Nightly", target_kind="container", target_name="note", ping_url="https://world:8443/ping/abc")
    expect("the job runs", run_job(sid)["status"], "done")
    wait("the message", lambda: len(seen()) >= n + 3, 30)
    got = seen()[n:]
    expect("the monitor hears of the start and the end", [x[1] for x in got if "/ping/" in x[1]], ["/ping/abc/start", "/ping/abc"])
    check("and a person of the result", any(x[1] == "/locked" and "Nightly" in x[3] for x in got), got)

    n = len(seen())
    docker("dst", "rm", "-f", "note")
    ask("/fail/2")  # the start of the job, and the first try to say that it failed
    run_job(sid)
    wait("the second try", lambda: len(seen()) >= n + 2, 40)
    got = seen()[n:]
    check("a failed job is reported with its reason", any(x[1] == "/ping/abc/fail" and "note" in x[3] for x in got), got)

    kuma = save_job(name="Weekly", target_kind="container", target_name="note", ping_url="http://world:8000/api/push/tok?status=up&msg=OK&ping=")
    n = len(seen())
    run_job(kuma)
    wait("Uptime Kuma", lambda: any("/api/push/" in x[1] for x in seen()[n:]), 20)
    got = [x for x in seen()[n:] if "/api/push/" in x[1]]
    check("Uptime Kuma hears that it is down", len(got) == 1 and got[0][0] == "GET" and got[0][1].startswith("/api/push/tok?status=down&msg="), got)



AGE_KEY = "AGE-SECRET-KEY-1GFPYYSJZGFPYYSJZGFPYYSJZGFPYYSJZGFPYYSJZGFPYYSJZGFPQ4EGAEX"


def scenario_encrypted():
    """Backups with a key and with a passphrase: made, checked, restored elsewhere, and opened by the real age tool."""
    reset("dst")
    on("dst", "sh", "-c", f"mkdir -p /srv/key; echo '{AGE_KEY}' > /srv/key/key")
    ddd_with("-v", "/srv/key:/key:ro", "-e", "DDD_ENCRYPTION_KEY_FILE=/key/key")
    docker("dst", "run", "-d", "--init", "--name", "notes", "-v", "notes:/data", "-e", "TOKEN=hidden-9f3a", "alpine:3.19", "sleep", "infinity")
    inside = lambda text: docker("dst", "exec", "notes", "sh", "-c", text)
    inside("cd /data; head -c 9000000 /dev/urandom > big; echo plain-7731 > note; seq 200000 > numbers")
    want = inside("cd /data && sha256sum *")
    on("dst", "mkdir", "-p", "/srv/blog")
    on("dst", "sh", "-c", "cat > /srv/blog/compose.yml", inp=b"""
name: blog
services:
  web: { image: "alpine:3.19", command: [sleep, infinity], init: true, volumes: ["wdata:/data"] }
  db: { image: "postgres:15-alpine", environment: { POSTGRES_USER: shop, POSTGRES_DB: shop, POSTGRES_PASSWORD: pw }, volumes: ["pdata:/var/lib/postgresql/data"] }
volumes: { wdata: {}, pdata: {} }
""")
    docker("dst", "compose", "-f", "/srv/blog/compose.yml", "up", "-d")
    wait("postgres", lambda: psql("dst", "blog-db-1", "select 1") == "1")
    psql("dst", "blog-db-1", "create table t(v text); insert into t values ('sealed')")
    docker("dst", "exec", "blog-web-1", "sh", "-c", "echo web-11 > /data/f")
    check("health names the public key", api("dst", "GET", "/api/health")["encryption"].startswith("age1zvk"), api("dst", "GET", "/api/health"))

    full = back_up("notes")["archive_name"]
    r = api("dst", "POST", "/api/backup/stack?sync=1", {"stack": "blog", "containers": ["blog-web-1", "blog-db-1"]})
    check("stack backup", r.get("ok") and r["status"] == "complete", r)
    stack = r["archive_name"]
    check("the names say that they are encrypted", full.endswith(".tar.gz.age") and stack.endswith(".age.tar") and all(a["encrypted"] for a in archives()), [full, stack])
    inside("echo later > /data/note2")
    small = back_up("notes", style="changes")
    check("a small one builds on it", small["base"] == full and small["archive_name"].endswith(".tar.gz.age"), small)
    r = api("dst", "POST", "/api/backup/stack?sync=1", {"stack": "blog", "containers": ["blog-web-1", "blog-db-1"], "style": "changes"})
    check("also for a stack", r.get("ok") and r["base"] == stack, r)
    files = fetch(full, stack, small["archive_name"], r["archive_name"])
    small_stack, small = r["archive_name"], small["archive_name"]
    check("nothing in them can be read", not any(w in d for d in files.values() for w in (b"hidden-9f3a", b"golden_record", b"plain-7731", b"\x1f\x8b\x08\x00\x00\x00\x00\x00")), "")
    check("the key is in no file of the backup folder", docker("dst", "run", "--rm", "-v", "ddd_backups:/b", "alpine:3.19", "sh", "-c", "grep -rl AGE-SECRET /b || true") == "")

    # The tool that everybody has, without DDD
    docker("dst", "run", "-d", "--init", "--name", "age", "-v", "ddd_backups:/b:ro", "-v", "/srv/key:/key:ro", "alpine:3.19", "sleep", "infinity")
    docker("dst", "exec", "age", "apk", "add", "-q", "age")
    age = lambda text: docker("dst", "exec", "age", "sh", "-c", text, check=False)
    expect("age opens a container's archive", age(f"age -d -i /key/key /b/{full} | tar xzO data/volumes/data/note"), "plain-7731")
    expect("and those in a stack", age(f"tar xO -f /b/{stack} containers/blog-web-1.tar.gz.age | age -d -i /key/key | tar xzO data/volumes/data/f"), "web-11")

    look = lambda n: api("dst", "GET", f"/api/backups/{n}/inspect")["scan"]
    for n in files:
        s = look(n)
        check(f"DDD checks {n}", s["ok"] and s["files_verified"] > 0, str(s)[:300])

    # A computer without the key, then with it
    reset("dst")
    for n, d in files.items():
        put(n, d)
    r = look(full)
    check("without the key it is refused with a hint", not r.get("ok") and "DDD_ENCRYPTION_KEY" in json.dumps(r), str(r)[:300])
    check("but not called damaged", full not in api("dst", "GET", "/api/backups").get("verified", {}), api("dst", "GET", "/api/backups").get("verified"))
    r = api("dst", "POST", "/api/restore/execute?sync=1", {"archive_filename": full, "mode": "direct"})
    check("nor when it is restored", not r["ok"] and r["error"].startswith("This backup is encrypted"), r.get("error"))
    check("and not restored", not r.get("ok") and "encrypted" in r["error"], r)
    ddd_with("-e", f"DDD_ENCRYPTION_KEY={AGE_KEY}")
    check("small one restored", restore(small).get("ok"))
    expect("all files are back", inside("cd /data && sha256sum big note numbers"), want)
    expect("and the later one", inside("cat /data/note2"), "later")
    r = api("dst", "POST", "/api/restore/stack/execute?sync=1", {"archive_filename": small_stack, "mode": "direct"})
    check("small stack restored", r.get("ok"), r.get("error"))
    wait("postgres", lambda: psql("dst", "blog-db-1", "select 1") == "1")
    expect("with its database", psql("dst", "blog-db-1", "select v from t"), "sealed")
    expect("and its files", docker("dst", "exec", "blog-web-1", "cat", "/data/f"), "web-11")

    d = bytearray(files[full])
    d[len(d) // 2] ^= 1
    put("notes_5.tar.gz.age", bytes(d))
    check("one changed bit is noticed", not look("notes_5.tar.gz.age").get("ok"))
    put("notes_6.tar.gz.age", files[full][:-65552])
    check("a cut-off file too", not look("notes_6.tar.gz.age").get("ok"))

    back_up("notes")
    # A passphrase instead of the key
    ddd_with("-e", "DDD_ENCRYPTION_PASSPHRASE=four random words here")
    r = back_up("notes", style="changes")
    check("without the old key a new full one is made", not r["base"] and any("key" in w for w in r["warnings"]), r["warnings"])
    phrase = r["archive_name"]
    check("a passphrase works as well", look(phrase).get("ok"), str(look(phrase))[:300])
    on("dst", "sh", "-c", f"docker run --rm -v ddd_backups:/b alpine:3.19 cat /b/{phrase} > /srv/key/p.age")
    docker("dst", "run", "-d", "--init", "--name", "age", "-v", "/srv/key:/k", "alpine:3.19", "sleep", "infinity")
    docker("dst", "exec", "age", "apk", "add", "-q", "age", "expect")
    age("""expect -c 'log_user 0; spawn sh -c "age -d -o /k/p.tgz /k/p.age"; expect "passphrase"; send "four random words here\r"; expect eof'""")
    expect("and age opens it", age("tar xzO -f /k/p.tgz data/volumes/data/note"), "plain-7731")

    # Settings that cannot work must never lead to a readable backup
    ddd_with("-e", "DDD_ENCRYPTION_KEY=age1zvkyg2lqzraa2lnjvqej32nkuu0ues2s82hzrye869xeexvn73equnujwj")
    n = len(archives())
    r = api("dst", "POST", "/api/backup/container?sync=1", {"container": "notes"})
    check("an unusable key stops backups", not r.get("ok") and "DDD_ENCRYPTION_KEY" in r["error"] and len(archives()) == n, r)
    expect("and is a problem", api("dst", "GET", "/api/health")["backups_ok"], False)


MINIO, MC = "cgr.dev/chainguard/minio:latest", "cgr.dev/chainguard/minio-client:latest"
HTTPD = "httpd:2.4-alpine"
ADDS_ONLY = """{"Version":"2012-10-17","Statement":[
 {"Effect":"Allow","Action":["s3:ListBucket"],"Resource":["arn:aws:s3:::vault"]},
 {"Effect":"Allow","Action":["s3:GetObject","s3:PutObject"],"Resource":["arn:aws:s3:::vault/*"]}]}"""


def scenario_cli():
    """Everything from the command line: list, back up, verify and restore, with exit codes a script can trust."""
    reset("dst")
    docker("dst", "run", "-d", "--init", "--name", "notes", "-e", "DB_PASSWORD=hidden-9f3a", "-v", "notes:/data", "alpine:3.19", "sleep", "infinity")
    docker("dst", "exec", "notes", "sh", "-c", "mkdir /data/a; echo one > /data/a/f; echo two > /data/g")

    def ddd(*args):
        p = subprocess.run(["docker", "exec", f"ddd-drill-{real('dst')}", "docker", "exec", "ddd", "/ddd", *args], capture_output=True, text=True, encoding="utf-8")
        return p.returncode, p.stdout.strip(), p.stderr.strip()

    code, out, _ = ddd("--help")
    check("help", code == 0 and "ddd restore <archive>" in out, out)
    code, _, err = ddd("backup", "notes", "--no-secret")
    check("a misspelled option stops it", code == 2 and "--no-secret" in err, (code, err))
    expect("and nothing was made", archives(), [])
    code, out, _ = ddd("backup", "notes", "--no-secrets")
    r = json.loads(out)
    check("a backup without secrets", code == 0 and r["ok"], out)
    name = r["archive_name"]
    record = api("dst", "GET", f"/api/backups/{name}/inspect")["scan"]["golden_record_json"]
    check("holds none", "hidden-9f3a" not in record and "DB_PASSWORD" in record, record[:500])
    check("one with them", ddd("backup", "notes")[0] == 0 and len(archives()) == 2)
    with_secrets = next(a["filename"] for a in archives() if a["filename"] != name)
    code, out, _ = ddd("list")
    check("the list", code == 0 and len(out.split("\n")) == 2 and name in out and "verified" in out, out)
    expect("as JSON", [a["filename"] for a in json.loads(ddd("list", "--json")[1])], [a["filename"] for a in archives()])
    code, out, _ = ddd("list", with_secrets, "data/volumes/data")
    check("the files in one", code == 0 and [l.split()[-1] for l in out.split("\n")] == ["data/volumes/data/a/", "data/volumes/data/g"], out)
    code, out, _ = ddd("verify", "--all")
    check("all are intact", code == 0 and out.count("ok ") == 2, out)
    on("dst", "docker", "run", "--rm", "-v", "ddd_backups:/b", "alpine:3.19", "sh", "-c", f"printf XXXX | dd of=/b/{name} bs=1 seek=400 conv=notrunc 2>/dev/null")
    code, out, _ = ddd("verify", name, with_secrets)
    check("a damaged one is found", code == 1 and "FAILED" in out and out.count("ok ") == 1, out)
    code, out, _ = ddd("list")
    check("and marked in the list", "DAMAGED" in out, out)
    check("an unknown one is an error", ddd("verify", "nope_1.tar.gz")[0] == 1)
    code, out, err = ddd("restore", name)
    check("a damaged one is not restored", code == 1 and err, (code, out, err))

    code, out, err = ddd("restore", with_secrets)
    check("restore makes a copy", code == 0 and "notes-restored" in out, (out, err))
    expect("with its files", docker("dst", "exec", "notes-restored", "cat", "/data/a/f", "/data/g"), "one\ntwo")
    docker("dst", "exec", "notes", "rm", "/data/g")
    code, out, err = ddd("restore", with_secrets, "--file", "data/volumes/data/g", "--file", "data/volumes/data/a/")
    check("files in the way are named", code == 1 and "a/f" in err, (out, err))
    code, out, err = ddd("restore", with_secrets, "--file", "data/volumes/data/g")
    check("a single file", code == 0 and docker("dst", "exec", "notes", "cat", "/data/g") == "two", (out, err))
    code, out, err = ddd("restore", with_secrets, "--mode", "direct")
    check("in place is refused while the old one is there", code == 1 and err, (out, err))
    docker("dst", "rm", "-fv", "notes")
    docker("dst", "volume", "rm", "notes")
    code, out, err = ddd("restore", with_secrets, "--mode", "direct", "--json")
    check("in place, as JSON", code == 0 and json.loads(out)["restored_container_name"] == "notes", (out, err))
    kinds = {h["kind"] for h in api("dst", "GET", "/api/history")["history"]}
    check("the web page knows about all of it", {"backup", "verify", "restore", "files_restore"} <= kinds, kinds)

    on("dst", "mkdir", "-p", "/srv/blog")
    on("dst", "sh", "-c", "cat > /srv/blog/compose.yml", inp=b"""
name: blog
services:
  web: { image: "alpine:3.19", command: [sleep, infinity], init: true, environment: { API_TOKEN: hidden-9f3a }, volumes: ["wdata:/data"] }
  job: { image: "alpine:3.19", command: [sleep, infinity], init: true, volumes: ["wdata:/data"] }
volumes: { wdata: {} }
""")
    docker("dst", "compose", "-f", "/srv/blog/compose.yml", "up", "-d")
    docker("dst", "exec", "blog-web-1", "sh", "-c", "echo web-11 > /data/f")
    code, out, err = ddd("stack", "blog", "--no-secrets")
    r = json.loads(out)
    check("a stack, by name only", code == 0 and len(r["containers"]) == 2, (out[:600], err))
    code, out, err = ddd("restore", r["archive_name"], "--name=-copy")
    check("and a copy of it", code == 0 and "blog-web-1-copy" in out, (out, err))
    expect("with its files", docker("dst", "exec", "blog-web-1-copy", "cat", "/data/f"), "web-11")


def look(archive, **q):
    return api("dst", "GET", f"/api/backups/{archive}/files?" + urllib.parse.urlencode(q))


def one_file(archive, path, **q):
    return api("dst", "GET", f"/api/backups/{archive}/files/download?" + urllib.parse.urlencode({"path": path, **q}))


def scenario_files(key=False):
    """Looking into archives, small ones and stacks, and getting single files out of them."""
    kind = "encrypted" if key else "plain"
    reset("dst")
    if key:
        on("dst", "sh", "-c", f"mkdir -p /srv/key; echo '{AGE_KEY}' > /srv/key/key")
        ddd_with("-v", "/srv/key:/key:ro", "-e", "DDD_ENCRYPTION_KEY_FILE=/key/key")
    on("dst", "mkdir", "-p", "/srv/conf")
    docker("dst", "run", "-d", "--init", "--name", "notes", "-v", "notes:/data", "-v", "/srv/conf:/conf", "alpine:3.19", "sleep", "infinity")
    inside = lambda text: docker("dst", "exec", "notes", "sh", "-c", text)
    inside("cd /data; mkdir -p a/b; echo keep > a/b/keep; echo old > a/b/edit; seq 100000 > numbers; ln -s numbers link; echo c > /conf/c.ini; chown -R 12:34 a; chmod 750 a/b; chmod 640 a/b/edit")
    settle_files()
    full = back_up("notes")["archive_name"]
    inside("echo new > /data/a/b/edit")
    small = back_up("notes", style="changes")["archive_name"]
    top = look(small)
    expect(f"{kind}: the mounts have their names", sorted(i["name"] for i in top["items"]), ["/conf", "/data"])
    root = next(i["path"] for i in top["items"] if i["name"] == "/data")
    conf = next(i["path"] for i in top["items"] if i["name"] == "/conf")
    expect(f"{kind}: a folder", [(i["name"], i["kind"], i["size"]) for i in look(small, folder=root)["items"]], [("a", "dir", 9), ("link", "symlink", 0), ("numbers", "file", 588895)])
    expect(f"{kind}: a search", [i["path"] for i in look(small, search="KEE")["items"]], [f"{root}/a/b/keep"])
    expect(f"{kind}: a file from the small one", one_file(small, f"{root}/a/b/edit"), b"new\n")
    expect(f"{kind}: one that is only in the full one", one_file(small, f"{root}/a/b/keep"), b"keep\n")
    expect(f"{kind}: the version before", one_file(full, f"{root}/a/b/edit"), b"old\n")
    with tarfile.open(fileobj=io.BytesIO(one_file(small, f"{root}/a")), mode="r:gz") as t:
        e = t.getmember("a/b/edit")
        expect(f"{kind}: a folder is a tar.gz", (sorted(t.getnames()), t.extractfile(e).read(), e.uid, e.mode), (["a", "a/b", "a/b/edit", "a/b/keep"], b"new\n", 12, 0o640))

    # The container keeps running.
    want = inside(STATE)
    inside("cd /data; rm -r a; echo broken > numbers; echo mine > mine; echo changed > /conf/c.ini")
    put_back = lambda *paths, **o: api("dst", "POST", "/api/restore/files?wait=true", {"archive_filename": small, "paths": paths, **o})
    r = put_back(f"{root}/a", f"{root}/numbers", f"{conf}/c.ini")
    check(f"{kind}: files in the way are named", not r["ok"] and r["existing_count"] == 2, r)
    expect(f"{kind}: and nothing was written", inside("cat /data/numbers /conf/c.ini; ls -A /data"), "broken\nchanged\nlink\nmine\nnumbers")
    r = put_back(f"{root}/a", f"{root}/numbers", f"{conf}/c.ini", overwrite=True)
    check(f"{kind}: they are put back", r["ok"] and r["files"] == 4 and not r["warnings"], r)
    expect(f"{kind}: what was not chosen stays", inside("cat /data/mine; rm /data/mine; cat /conf/c.ini; ls -A /data | wc -l"), "mine\nc\n3")
    now = inside(STATE)
    same = lambda text: sorted(l for l in text.split("\n") if "a/b" in l or "numbers" in l)
    expect(f"{kind}: owner, mode and time are as they were", same(now), same(want))
    r = put_back(f"{root}/a/b/edit", f"{root}/numbers", to_folder="/srv/out")
    expect(f"{kind}: into another folder", on("dst", "sh", "-c", "cat /srv/out/edit; wc -l < /srv/out/numbers; ls -A /srv/out"), "new\n100000\nedit\nnumbers")
    on("dst", "sh", "-c", "mkdir -p /etc/trap; ln -sfn /etc/trap /srv/trap")
    r = put_back(f"{root}/a/b/edit", to_folder="/srv/trap")
    check(f"{kind}: not into a folder that is a link into the system", not r["ok"] and "Security error" in r["error"] and on("dst", "ls", "-A", "/etc/trap") == "", r)
    inside("mv /data/a /data/a2; mkdir /data/out; ln -s out /data/a")
    r = put_back(f"{root}/a/b/edit", overwrite=True)
    check(f"{kind}: nor through a link in the volume", not r["ok"] and "is not a folder" in r["error"] and inside("ls -A /data/out") == "", r)
    inside("rm -r /data/a /data/out; mv /data/a2 /data/a")
    said = json.loads(api("dst", "POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "ddd_restore_files", "arguments": {"archive_filename": small, "paths": [f"{root}/a/b/keep"]}}})["result"]["content"][0]["text"])
    check(f"{kind}: an agent has to confirm", not said["ok"] and "confirm" in said["error"], said)

    on("dst", "mkdir", "-p", "/srv/grow")
    on("dst", "sh", "-c", "cat > /srv/grow/compose.yml", inp=(GROW + "volumes: { gdb: {}, gweb: {} }\n").encode())
    docker("dst", "compose", "-f", "/srv/grow/compose.yml", "up", "-d", "--wait")
    docker("dst", "exec", "grow-web-1", "sh", "-c", "echo web > /data/x")
    r = api("dst", "POST", "/api/backup/stack?sync=1", {"stack": "grow", "containers": ["grow-db-1", "grow-web-1"]})
    check(f"{kind}: stack backup", r.get("ok"), r)
    stack = r["archive_name"]
    expect(f"{kind}: a stack names its services", sorted(look(stack)["services"]), ["grow-db-1", "grow-web-1"])
    web = look(stack, service="grow-web-1")["items"][0]["path"]
    expect(f"{kind}: a file of one of them", one_file(stack, f"{web}/x", service="grow-web-1"), b"web\n")
    docker("dst", "exec", "grow-web-1", "rm", "/data/x")
    r = api("dst", "POST", "/api/restore/files?wait=true", {"archive_filename": stack, "service": "grow-web-1", "paths": [f"{web}/x"]})
    check(f"{kind}: and back into its volume", r["ok"] and docker("dst", "exec", "grow-web-1", "cat", "/data/x") == "web", r)
    db = look(stack, service="grow-db-1")
    pg = next(i["path"] for i in db["items"] if i["name"].startswith("/var/lib"))
    r = api("dst", "POST", "/api/restore/files?wait=true", {"archive_filename": stack, "service": "grow-db-1", "paths": [f"{pg}/PG_VERSION"], "overwrite": True})
    check(f"{kind}: files of a database server do not go back one by one", not r["ok"] and "only work together" in r["error"], r)
    left = [f for f in docker("dst", "run", "--rm", "-v", "ddd_backups:/b", "alpine:3.19", "ls", "-A", "/b").split("\n") if f not in (".ddd", ".ddd-mount-ok", full, small, stack)]
    expect(f"{kind}: no leftovers", left, [])


def scenario_files_encrypted():
    scenario_files(key=True)


def scenario_offsite():
    """Copies in a locked bucket, with a key that may only add; breaks on the way; and back on an empty computer."""
    reset("dst")
    need("dst", MINIO)
    need("dst", MC)
    make_certs()
    on("dst", "sh", "-c", "mkdir -p /srv/certs/minio; cd /srv/certs; cp good.crt minio/public.crt; cp good.key minio/private.key; cat > adds.json", inp=ADDS_ONLY.encode())
    docker("dst", "network", "create", "lan")
    docker("dst", "run", "-d", "--name", "world", "--network", "lan", "--user", "0", "-v", "s3:/data", "-v", "/srv/certs/minio:/c:ro",
           "-e", "MINIO_ROOT_USER=root", "-e", "MINIO_ROOT_PASSWORD=rootpassword", MINIO, "server", "/data", "--certs-dir", "/c", "--address", ":443")
    mc = lambda *a, check=True: docker("dst", "run", "--rm", "--network", "lan", "-v", "/srv/certs:/w:ro", "-e", "MC_HOST_s=https://root:rootpassword@world", MC, "--insecure", *a, check=check)
    wait("MinIO", lambda: "vault" in mc("mb", "--with-lock", "s/vault"), 30)
    mc("mb", "s/plain")
    mc("retention", "set", "--default", "COMPLIANCE", "1d", "s/vault")
    mc("admin", "policy", "create", "s", "adds", "/w/adds.json")
    mc("admin", "user", "add", "s", "adder", "adderpassword")
    mc("admin", "policy", "attach", "s", "adds", "--user", "adder")

    trust = ("--network", "lan", "-v", "/srv/certs/ca.crt:/ca.crt:ro", "-e", "DDD_CA_FILE=/ca.crt", "-e", "DDD_S3_ENDPOINT=https://world")
    s3 = lambda bucket="vault", key="adder", secret="adderpassword": (*trust, "-e", f"DDD_S3_BUCKET={bucket}", "-e", f"DDD_S3_ACCESS_KEY={key}", "-e", f"DDD_S3_SECRET_KEY={secret}")
    status = lambda: api("dst", "GET", "/api/offsite")["offsite"]
    there = lambda: {a["name"]: a["size"] for a in api("dst", "GET", "/api/offsite/archives")["archives"]}
    settled = lambda: wait("the copies", lambda: (lambda o: not o["waiting"] and o["looked"])(status()), 90)
    health = lambda: api("dst", "GET", "/api/health")

    # Settings that do not work are a problem that everybody sees
    for args, word in ((s3(secret="wrongpassword"), "secret key"), (s3(key="nobody"), "not known"), (s3("nowhere", "root", "rootpassword"), "nowhere"), (s3(bucket=""), "DDD_S3_BUCKET")):
        ddd_with(*args)
        wait("the first look", lambda: status()["problem"], 20)
        check(f"a wrong setting is named: {word}", word in status()["problem"] and not health()["backups_ok"], status()["problem"])

    ddd_with(*s3())
    docker("dst", "run", "-d", "--init", "--name", "notes", "-v", "notes:/data", "alpine:3.19", "sleep", "infinity")
    inside = lambda text: docker("dst", "exec", "notes", "sh", "-c", text)
    inside("cd /data; head -c 170000000 /dev/urandom > big; echo one > note")
    want = inside("sha256sum /data/big")
    memory = lambda: json.loads(docker("dst", "run", "--rm", "-v", "ddd_backups:/b", "alpine:3.19", "cat", "/b/.ddd/offsite.json"))
    full = back_up("notes")["archive_name"]
    wait("the upload to begin", lambda: status()["sent_bytes"] > 0 or full in status()["copied"], 40)
    docker("dst", "kill", "ddd")
    half = memory()["half"]
    check("a killed upload is remembered", half["name"] == full and half["etags"], half["name"])
    docker("dst", "start", "ddd")
    wait("DDD", lambda: status()["sent_bytes"] > len(half["etags"]) * half["part_bytes"] or full in status()["copied"], 40)
    docker("dst", "restart", "-t", "0", "world")
    wait("MinIO again", lambda: api("dst", "GET", "/api/offsite/archives")["ok"], 30)
    settled()
    size = {a["filename"]: a["size_bytes"] for a in archives()}
    expect("it is there after both breaks", there(), size)
    expect("and no half of it is left behind", mc("ls", "--incomplete", "--recursive", "s/vault"), "")
    check("the bucket has locked it", "COMPLIANCE" in mc("retention", "info", f"s/vault/ddd/{full}"))
    check("the short break was no problem", health()["backups_ok"], health()["problems"])

    # A job with small backups and a rule that deletes old ones, whose copies the locked bucket keeps
    api("dst", "POST", "/api/settings", {"offsite_delete": "follow"})
    sid = save_job(name="Often", target_kind="container", target_name="notes", keep_last=1)
    for i in range(2):
        inside(f"echo {i} > /data/n{i}")
        expect("a run of the job", run_job(sid)["status"], "done")
        settled()
    inside("echo two > /data/note")
    small = back_up("notes", style="changes")["archive_name"]
    settled()
    first = [n for n in there() if n not in {a["filename"] for a in archives()}]
    expect("the older one is deleted here, and its copy stays", len(first), 1)
    log = lambda: [a for a in api("dst", "GET", "/api/audit")["audit"] if a["action"] == "offsite"]
    wait("the refusal", lambda: any("keeps it" in a["detail"] for a in log()), 40)
    check("which is no problem", health()["backups_ok"], health()["problems"])
    save_job(name="Home", target_kind="container", target_name="notes", keep_last=1, offsite=False)
    home = [s["id"] for s in api("dst", "GET", "/api/schedules")["schedules"] if s["name"] == "Home"][0]
    expect("a job that stays at home", run_job(home)["status"], "done")
    api("dst", "POST", "/api/offsite/check")
    time.sleep(4)
    settled()
    stays = [a["filename"] for a in archives() if a["filename"] not in there()]
    expect("is not copied", len(stays), 1)

    # Somebody else's file of the same name is not replaced
    clash = "clash_1700000000.tar.gz"
    on("dst", "sh", "-c", "echo not-ours > /srv/certs/x")
    mc("cp", "/w/x", f"s/vault/ddd/{clash}")
    put(clash, fetch(small)[small])
    api("dst", "POST", "/api/offsite/check")
    wait("the refusal", lambda: clash in status()["problem"], 40)
    expect("a different file there is never overwritten", mc("cat", f"s/vault/ddd/{clash}"), "not-ours")
    api("dst", "DELETE", f"/api/backups/{clash}")

    # An empty computer that only knows the bucket
    docker("dst", "rm", "-f", "notes", "ddd")
    docker("dst", "volume", "rm", "notes", "ddd_backups")
    ddd_with(*s3())
    all_there = there()
    check("the new computer sees them", small in all_there and not archives(), all_there)
    r = api("dst", "POST", "/api/offsite/fetch", {"archive_filename": "ghost_1700000000.tar.gz"})
    job = lambda i: api("dst", "GET", f"/api/jobs/{i}")
    job = lambda i, get=job: (lambda j: j.get("job", j))(get(i))
    wait("no such file", lambda: job(r["job_id"])["status"] == "failed")
    r = api("dst", "POST", "/api/offsite/fetch", {"archive_filename": small})
    wait("the download to begin", lambda: job(r["job_id"])["progress_pct"] > 5, 40)
    docker("dst", "restart", "-t", "0", "world")
    wait("the download", lambda: job(r["job_id"])["status"] in ("done", "failed"), 90)
    expect("it comes back in spite of a break", job(r["job_id"])["status"], "done")
    base = [a["base"] for a in archives() if a["filename"] == small][0]
    expect("with the full one it needs", {a["filename"]: a["size_bytes"] for a in archives()}, {n: all_there[n] for n in (small, base)})
    check("and with the time of the backup", all(str(a["modified_epoch"]) in a["filename"] for a in archives()), archives())
    check("restored", restore(small).get("ok"))
    expect("every byte", inside("sha256sum /data/big"), want)
    expect("and what changed", inside("cat /data/note /data/n1"), "two\n1")
    settled()
    expect("nothing goes up twice", there(), all_there)
    r = api("dst", "POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "ddd_list_offsite", "arguments": {}}})
    check("an agent sees them too", small in json.dumps(r) and not r["result"].get("isError"), str(r)[:300])
    r = api("dst", "POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "ddd_fetch_offsite", "arguments": {"archive_filename": full}}})
    check("and brings one back", full in [a["filename"] for a in archives()], str(r)[:300])

    # A bucket that lets DDD delete: copies follow the rule of the job, and nothing else
    ddd_with(*s3("plain", "root", "rootpassword"))
    api("dst", "POST", "/api/settings", {"offsite_delete": "follow"})
    settled()
    expect("another bucket gets all of them", set(there()), {a["filename"] for a in archives()})
    inside("rm /data/big")
    sid = save_job(name="Two", target_kind="container", target_name="notes", keep_last=1)
    run_job(sid)
    settled()
    gone = max(archives(), key=lambda a: a["modified_epoch"])["filename"]
    time.sleep(1.1)
    run_job(sid)
    wait("the copy to follow", lambda: gone not in there(), 60)
    settled()
    expect("only that copy was deleted", set(there()), {a["filename"] for a in archives()})
    api("dst", "DELETE", f"/api/backups/{full}")
    api("dst", "POST", "/api/offsite/check")
    time.sleep(3)
    check("a backup deleted by hand keeps its copy", full in there(), there())


def scenario_hooks():
    """The user's own commands around a backup: the second one gets its turn whatever happens."""
    reset("dst")
    # Docker calls a container unhealthy after a pause until its next check, although no check has failed.
    for name, cmd in (("calm", "true"), ("sick", "false")):
        docker("dst", "run", "-d", "--init", "--name", name, "--health-cmd", cmd, "--health-interval", "2s", "--health-retries", "1", "-v", f"{name}:/data", "alpine:3.19", "sleep", "infinity")
    state = lambda name: next(c["status"] for c in api("dst", "GET", "/api/containers")["standalone"] if c["name"] == name)
    wait("both to be checked", lambda: "(healthy)" in state("calm") and "(unhealthy)" in state("sick"))
    docker("dst", "pause", "calm"), docker("dst", "unpause", "calm")
    raw = docker("dst", "ps", "-f", "name=calm", "--format", "{{.Status}}")
    check("a container that was only paused is not called unhealthy", "unhealthy" not in state("calm") and "(unhealthy)" in state("sick"), (raw, state("calm"), state("sick")))
    docker("dst", "rm", "-f", "calm", "sick")

    docker("dst", "run", "-d", "--init", "--name", "notes", "-v", "notes:/data", "alpine:3.19", "sleep", "infinity")
    inside = lambda text: docker("dst", "exec", "notes", "sh", "-c", text)
    own = lambda pre, post="rm /data/frozen; echo after >> /data/log", limit=0, target="container:notes": api("dst", "POST", "/api/container-settings", {"target": target, "pre_exec": pre, "post_exec": post, "exec_timeout_s": limit})
    raw = lambda **o: api("dst", "POST", "/api/backup/container?sync=1", {"container": "notes", **o})
    log = lambda: inside("cat /data/log 2>/dev/null; rm -f /data/log").split()
    names = lambda: [a["filename"] for a in archives()]
    begin = "echo before >> /data/log; touch /data/frozen"

    check("they are saved", own(begin)["ok"])
    full = back_up("notes")["archive_name"]
    root = look(full)["items"][0]["path"]
    expect("the first one ran before the files were copied", sorted(i["name"] for i in look(full, folder=root)["items"]), ["frozen", "log"])
    expect("and the second one after that", (log(), inside("ls /data")), (["before", "after"], ""))
    r = raw(scope="config_only")
    check("a backup of the settings alone needs none", r["ok"] and not log(), r)

    inside("printf '#!/bin/sh\\necho wrong password $1 >&2; exit 3\\n' > /bin/app; chmod 755 /bin/app")
    own(f"{begin}; app hunter22")
    n = names()
    r = raw()
    check("a first one that fails means no backup", not r["ok"] and "code 3: wrong password" in r["error"] and names() == n, r)
    check("what it says is shown without the command", "hunter22" not in json.dumps([r, api("dst", "GET", "/api/history")]), r)
    expect("and the second one still ran", log(), ["before", "after"])

    own(f"{begin}; sleep 777", limit=2)
    t = time.time()
    r = raw()
    check("one that takes too long is ended", not r["ok"] and "longer than 2 seconds" in r["error"] and time.time() - t < 25, r)
    expect("with all it started, and the second one ran", (inside("ps | grep -c '[s]leep 777' || true"), log()), ("0", ["before", "after"]))
    own("sleep 888 & echo before >> /data/log; touch /data/frozen")
    t = time.time()
    back_up("notes")
    check("something in the background does not hold it up", time.time() - t < 30, time.time() - t)
    expect("background: both ran", log(), ["before", "after"])
    inside("pkill sleep -f 888 || true")

    own(f"{begin}; sleep 999", limit=600)
    n = names()
    j = api("dst", "POST", "/api/backup/container", {"container": "notes"})["job_id"]
    wait("the first one to run", lambda: inside("cat /data/log 2>/dev/null || true") == "before")
    api("dst", "POST", f"/api/jobs/{j}/cancel")
    wait("the end", lambda: api("dst", "GET", f"/api/jobs/{j}")["job"]["status"] not in ("queued", "running"), 40)
    expect("a cancelled backup: nothing goes on, and the second one ran", (inside("ps | grep -c '[s]leep 999' || true"), log(), names()), ("0", ["before", "after"], n))

    j = api("dst", "POST", "/api/backup/container", {"container": "notes"})["job_id"]
    wait("the first one to run", lambda: inside("cat /data/log 2>/dev/null || true") == "before")
    docker("dst", "kill", "ddd")
    time.sleep(2)
    expect("DDD is killed on the way", inside("cat /data/log"), "before")
    docker("dst", "start", "ddd")
    wait("DDD makes up for it", lambda: "after" in inside("cat /data/log"), 40)
    expect("the second one ran once", log(), ["before", "after"])
    wait("and nothing is owed", lambda: meta(".ddd/hooks/* 2>/dev/null || true") == "", 10)
    inside("pkill sleep -f 999 || true")

    own(begin, "rm /data/frozen; echo after >> /data/log; app hunter22")
    sid = save_job(name="Often", target_kind="container", target_name="notes")
    n = names()
    j = run_job(sid)
    new = [f for f in names() if f not in n]
    s = job_state(sid)
    check("a second one that fails is a problem of the job", s["last_status"] == "partial" and "backup itself is fine" in s["last_error"] and "wrong password" in s["last_error"], s)
    check("but not of the backup", len(new) == 1 and api("dst", "GET", "/api/backups")["scopes"].get(new[0]) != "partial", new)
    log()

    own(begin)
    docker("dst", "stop", "-t", "1", "notes")
    r = raw()
    check("a container that is not running needs none", r["ok"], r)
    docker("dst", "start", "notes")
    expect("so none ran", log(), [])
    check("a stack has none of its own", "one container" in own("true", target="stack:blog").get("error", ""))
    own("true", "", target="container:ddd")
    r = api("dst", "POST", "/api/backup/container?sync=1", {"container": "ddd"})
    check("a container without a shell is named", not r["ok"] and "no shell" in r["error"], r)

    # Two containers of a stack at once
    on("dst", "mkdir", "-p", "/srv/two")
    on("dst", "sh", "-c", "cat > /srv/two/compose.yml", inp=b"name: two\nservices:\n  a: { image: 'alpine:3.19', init: true, command: sleep infinity, volumes: ['va:/data'] }\n  b: { image: 'alpine:3.19', init: true, command: sleep infinity, volumes: ['vb:/data'] }\nvolumes: { va: {}, vb: {} }\n")
    docker("dst", "compose", "-f", "/srv/two/compose.yml", "up", "-d")
    for c in ("two-a-1", "two-b-1"):
        own("echo before >> /data/log", "echo after >> /data/log", target=f"container:{c}")
    r = api("dst", "POST", "/api/backup/stack?sync=1", {"stack": "two", "containers": ["two-a-1", "two-b-1"]})
    check("stack backup", r["ok"] and r["status"] == "complete", r)
    expect("each has its own", [docker("dst", "exec", c, "cat", "/data/log") for c in ("two-a-1", "two-b-1")], ["before\nafter"] * 2)


def scenario_metrics():
    """What Prometheus reads, compared with what happened."""
    reset("dst")
    def metrics():
        text = on("dst", "wget", "-qO-", "http://127.0.0.1:8080/metrics")
        return {l.rsplit(" ", 1)[0]: int(l.rsplit(" ", 1)[1]) for l in text.strip().split("\n") if l and not l.startswith("#")}
    m = metrics()
    expect("nothing yet", (m["ddd_backups_ok"], m["ddd_archives"], m['ddd_backups_total{result="ok"}'], m["ddd_offsite_enabled"]), (1, 0, 0, 0))
    docker("dst", "run", "-d", "--init", "--name", "notes", "-v", "notes:/data", "alpine:3.19", "sh", "-c", "head -c 100000 /dev/urandom > /data/x; sleep infinity")
    settle_files()
    name = back_up("notes")["archive_name"]
    m, a = metrics(), archives()[0]
    label = '{kind="container",target="notes"}'
    expect("the last backup", (m["ddd_last_backup_timestamp_seconds" + label], m["ddd_last_backup_size_bytes" + label], m["ddd_last_backup_success" + label]), (a["modified_epoch"], a["size_bytes"], 1))
    expect("counted and checked", (m['ddd_backups_total{result="ok"}'], m['ddd_archive_checks{result="good"}'], m["ddd_archives_bytes"]), (1, 1, a["size_bytes"]))
    if "microsoft" in docker("dst", "run", "--rm", "alpine:3.19", "uname", "-r"):
        # Here Docker's disk is a file on Windows, and nothing in the test can see that drive.
        check("no free space is named that DDD cannot be sure of", "ddd_backup_folder_free_bytes" not in m, m)
    else:
        free = int(docker("dst", "run", "--rm", "-v", "ddd_backups:/b", "alpine:3.19", "sh", "-c", "df -P -k /b | awk 'NR==2 {print $4}'")) * 1024
        check("free space as df says", abs(m["ddd_backup_folder_free_bytes"] - free) < 200e6, (m["ddd_backup_folder_free_bytes"], free))
    sid = save_job(name="Gone", target_kind="container", target_name="ghost", retries=0)
    run_job(sid)
    m = metrics()
    job = f'{{id="{sid}",job="Gone"}}'
    expect("a job that failed", (m["ddd_job_ok" + job], m["ddd_backups_ok"], m["ddd_problems"], m['ddd_backups_total{result="failed"}'], m['ddd_last_backup_success{kind="container",target="ghost"}']), (0, 0, 1, 1, 0))
    check("and never worked", "ddd_job_last_success_timestamp_seconds" + job not in m and m["ddd_job_next_run_timestamp_seconds" + job] > time.time(), m)
    docker("dst", "run", "--rm", "-v", "ddd_backups:/b", "alpine:3.19", "rm", "/b/.ddd-mount-ok")
    m = metrics()
    check("without the backup folder", m["ddd_backup_folder_mounted"] == 0 and m["ddd_backups_ok"] == 0 and "ddd_archives" not in m, m)


DAV_CONF = """
ServerName world
Listen 443
LoadModule mpm_event_module modules/mod_mpm_event.so
LoadModule unixd_module modules/mod_unixd.so
LoadModule authn_core_module modules/mod_authn_core.so
LoadModule authn_file_module modules/mod_authn_file.so
LoadModule authz_core_module modules/mod_authz_core.so
LoadModule authz_user_module modules/mod_authz_user.so
LoadModule auth_basic_module modules/mod_auth_basic.so
LoadModule dav_module modules/mod_dav.so
LoadModule dav_fs_module modules/mod_dav_fs.so
LoadModule ssl_module modules/mod_ssl.so
User daemon
Group daemon
DavLockDBType sdbm
DavLockDB /tmp/lock
ErrorLog /proc/self/fd/2
SSLEngine on
SSLCertificateFile /w/good.crt
SSLCertificateKeyFile /w/good.key
DocumentRoot /dav
<Directory /dav>
  Dav On
  AuthType Basic
  AuthName files
  AuthUserFile /w/users
  Require valid-user
</Directory>
"""


def scenario_webdav():
    """Copies in a folder on Apache's WebDAV server; breaks on the way; and back on an empty computer."""
    reset("dst")
    need("dst", HTTPD)
    make_certs()
    on("dst", "sh", "-c", "cat > /srv/certs/dav.conf; rm -rf /srv/dav; mkdir -p /srv/dav; chmod 777 /srv/dav", inp=DAV_CONF.encode())
    docker("dst", "run", "--rm", "-v", "/srv/certs:/w", HTTPD, "htpasswd", "-bc", "/w/users", "adder", "pass:word 1")
    docker("dst", "network", "create", "lan")
    docker("dst", "run", "-d", "--name", "world", "--network", "lan", "-v", "/srv/certs:/w:ro", "-v", "/srv/dav:/dav", HTTPD, "httpd-foreground", "-f", "/w/dav.conf")
    files = lambda: sorted(on("dst", "sh", "-c", "cd /srv/dav/home/nas\\ 1 2>/dev/null && ls -A").split("\n"))

    trust = ("--network", "lan", "-v", "/srv/certs/ca.crt:/ca.crt:ro", "-e", "DDD_CA_FILE=/ca.crt")
    dav = lambda path="/home/nas%201/", user="adder", secret="pass:word 1": (*trust, "-e", f"DDD_WEBDAV_URL=https://world{path}", "-e", f"DDD_WEBDAV_USER={user}", "-e", f"DDD_WEBDAV_PASSWORD={secret}")
    status = lambda: api("dst", "GET", "/api/offsite")["offsite"]
    there = lambda: {a["name"]: a["size"] for a in api("dst", "GET", "/api/offsite/archives")["archives"]}
    settled = lambda: wait("the copies", lambda: (lambda o: not o["waiting"] and o["looked"])(status()), 90)
    health = lambda: api("dst", "GET", "/api/health")

    for args, word in ((dav(secret="wrong"), "password is wrong"), (dav(user=""), "DDD_WEBDAV_USER"), (dav(path="/?x"), "address of a folder"), ((*dav(), "-e", "DDD_S3_BUCKET=b"), "Use only one")):
        ddd_with(*args)
        wait("the first look", lambda: status()["problem"], 20)
        said = json.dumps([status(), health()])
        check(f"a wrong setting is named: {word}", word in status()["problem"] and not health()["backups_ok"] and "pass:word" not in said, said[:400])

    ddd_with(*dav())
    wait("the folder", lambda: status()["looked"], 20)
    check("folders that are missing are made", on("dst", "ls", "/srv/dav/home") == "nas 1" and not status()["problem"], status())
    docker("dst", "run", "-d", "--init", "--name", "notes", "-v", "notes:/data", "alpine:3.19", "sleep", "infinity")
    inside = lambda text: docker("dst", "exec", "notes", "sh", "-c", text)
    inside("cd /data; head -c 200000000 /dev/urandom > big; echo one > note")
    want = inside("sha256sum /data/big")
    full = back_up("notes")["archive_name"]
    wait("the upload to begin", lambda: status()["sent_bytes"] > 0 or full in status()["copied"], 40)
    docker("dst", "kill", "ddd")
    check("DDD was killed on the way", full not in files(), files())
    docker("dst", "start", "ddd")
    wait("the upload to go on", lambda: status()["sent_bytes"] > 0 or full in status()["copied"], 40)
    docker("dst", "restart", "-t", "0", "world")
    wait("the server again", lambda: api("dst", "GET", "/api/offsite/archives")["ok"], 30)
    settled()
    size = {a["filename"]: a["size_bytes"] for a in archives()}
    expect("it is there after both breaks", there(), size)
    expect("whole", on("dst", "sh", "-c", f"sha256sum < '/srv/dav/home/nas 1/{full}'"), docker("dst", "run", "--rm", "-v", "ddd_backups:/b", "alpine:3.19", "sh", "-c", f"sha256sum < /b/{full}"))
    check("and no half of it is left behind", not [f for f in files() if f.endswith(".uploading")], files())
    check("the short break was no problem", health()["backups_ok"], health()["problems"])

    inside("echo two > /data/note")
    small = back_up("notes", style="changes")["archive_name"]
    settled()
    # Somebody else's file of the same name is not replaced, also when it comes while DDD is sending
    clash = "clash_1700000000.tar.gz"
    on("dst", "sh", "-c", f"echo not-ours > '/srv/dav/home/nas 1/{clash}'")
    put(clash, fetch(small)[small])
    api("dst", "POST", "/api/offsite/check")
    wait("the refusal", lambda: clash in status()["problem"], 40)
    expect("a different file there is never overwritten", on("dst", "cat", f"/srv/dav/home/nas 1/{clash}"), "not-ours")
    api("dst", "DELETE", f"/api/backups/{clash}")

    # A stack, a job whose old copies follow, and the settings
    sid = save_job(name="Often", target_kind="container", target_name="notes", keep_last=1, backup_style="changes")
    wait("the settings", lambda: any(f.startswith("ddd-config_") for f in files()), 60)

    # An empty computer
    docker("dst", "rm", "-f", "notes", "ddd")
    docker("dst", "volume", "rm", "notes", "ddd_backups")
    ddd_with(*dav())
    all_there = there()
    check("the new computer sees them", small in all_there and not archives(), all_there)
    r = api("dst", "POST", "/api/config/import", {"offsite": max(f for f in files() if f.startswith("ddd-config_"))})
    check("and gets the job back", r.get("ok") and [s["name"] for s in api("dst", "GET", "/api/schedules")["schedules"]] == ["Often"], r)
    r = api("dst", "POST", "/api/offsite/fetch", {"archive_filename": small})
    job = lambda i: (lambda j: j.get("job", j))(api("dst", "GET", f"/api/jobs/{i}"))
    wait("the download to begin", lambda: job(r["job_id"])["progress_pct"] > 5, 40)
    docker("dst", "restart", "-t", "0", "world")
    wait("the download", lambda: job(r["job_id"])["status"] in ("done", "failed"), 90)
    expect("it comes back in spite of a break", job(r["job_id"])["status"], "done")
    base = [a["base"] for a in archives() if a["filename"] == small][0]
    expect("with the full one it needs", {a["filename"]: a["size_bytes"] for a in archives()}, {n: all_there[n] for n in (small, base)})
    check("restored", restore(small).get("ok"))
    expect("every byte", inside("sha256sum /data/big"), want)
    expect("and what changed", inside("cat /data/note"), "two")
    settled()
    expect("nothing goes up twice", there(), all_there)

    # Copies follow the rule of the job, and nothing else
    api("dst", "POST", "/api/settings", {"offsite_delete": "follow"})
    inside("rm /data/big")
    sid = save_job(name="Two", target_kind="container", target_name="notes", keep_last=1)
    run_job(sid)
    settled()
    gone = max(archives(), key=lambda a: a["modified_epoch"])["filename"]
    time.sleep(1.1)
    run_job(sid)
    wait("the copy to follow", lambda: gone not in there(), 60)
    settled()
    check("only that copy was deleted", {small, base, clash} <= set(there()) and {a["filename"] for a in archives()} <= set(there()), there())


def meta(path, text=None):
    """Read or write a file that DDD keeps for itself."""
    run = ("run", "--rm", "-i", "-v", "ddd_backups:/b", "alpine:3.19", "sh", "-c")
    return docker("dst", *run, f"cat /b/{path}") if text is None else docker("dst", *run, f"cat > /b/{path}", inp=text.encode())


def scenario_rot():
    """A disk that changes a backup without a trace: same name, size and time."""
    reset("dst")
    on("dst", "mkdir", "-p", "/srv/grow")
    on("dst", "sh", "-c", "cat > /srv/grow/compose.yml", inp=(GROW + "volumes: { gdb: {}, gweb: {} }\n").encode())
    docker("dst", "compose", "-f", "/srv/grow/compose.yml", "up", "-d", "--wait")
    docker("dst", "run", "-d", "--init", "--name", "notes", "-v", "notes:/data", "alpine:3.19", "sleep", "infinity")
    docker("dst", "exec", "notes", "sh", "-c", "head -c 3000000 /dev/urandom > /data/big")
    good = back_up("notes")["archive_name"]
    time.sleep(1.1)
    bad = back_up("notes")["archive_name"]
    r = api("dst", "POST", "/api/backup/stack?sync=1", {"stack": "grow", "containers": ["grow-db-1", "grow-web-1"]})
    stack = r["archive_name"]
    health = lambda: api("dst", "GET", "/api/health")
    check("every backup is good at first", health()["backups_ok"], health())
    was = {x["filename"]: x["scope"] for x in json.loads(meta(".ddd/checked_at.json"))}
    expect("a new backup counts as read", sorted(was), sorted([good, bad, stack]))
    docker("dst", "run", "--rm", "-v", "ddd_backups:/b", "alpine:3.19", "sh", "-c",
           f"cd /b; touch -r {bad} /tmp/t; printf XXXX | dd of={bad} bs=1 seek=1500000 conv=notrunc 2>/dev/null; touch -r /tmp/t {bad}")
    meta(".ddd/checked_at.json", json.dumps([{"filename": f, "scope": "5"} for f in was]))
    # Read long ago, and the files are newer than that, but DDD knows them as good: they count as read when they were made.
    old = "touch -d '2020-01-01 00:00:00' " + " ".join(f"/b/{f}" for f in was)
    docker("dst", "run", "--rm", "-v", "ddd_backups:/b", "alpine:3.19", "sh", "-c", old)
    wait("the regular check", lambda: not health()["backups_ok"], 90)
    wait("the others", lambda: all(int(x["scope"]) > 1e9 for x in json.loads(meta(".ddd/checked_at.json"))), 60)
    h = health()
    check("the damaged backup is named, and only that", len(h["problems"]) == 1 and bad in h["problems"][0], h["problems"])
    expect("the catalog knows it as well", api("dst", "GET", "/api/backups")["verified"], {good: True, stack: True, bad: False})
    e = [x for x in api("dst", "GET", "/api/history")["history"] if x["kind"] == "verify"]
    check("and it is in the history once", len(e) == 1 and e[0]["archive_name"] == bad and not e[0]["ok"], e)
    api("dst", "POST", "/api/settings", {"default_compression_level": 6, "verify_every_days": 0})
    expect("the check can be switched off", api("dst", "GET", "/api/settings")["settings"]["verify_every_days"], 0)
    api("dst", "DELETE", f"/api/backups/{bad}")
    check("health is good again without it", health()["backups_ok"], health())


def drill_now(archive):
    j = api("dst", "POST", "/api/drills", {"archive_filename": archive})
    check("the test is accepted", j.get("ok"), j)
    wait("the test", lambda: api("dst", "GET", f"/api/jobs/{j['job_id']}")["job"]["status"] not in ("queued", "running"), 260)
    return api("dst", "GET", f"/api/jobs/{j['job_id']}")["job"]


def everything():
    """All that Docker has, to see that nothing is left."""
    return tuple(sorted(docker("dst", *cmd).split("\n")) for cmd in (
        ("ps", "-a", "--no-trunc", "--format", "{{.ID}} {{.Names}} {{.State}}"), ("volume", "ls", "-q"), ("network", "ls", "-q"), ("images", "-q")))


def scenario_rehearsal():
    """Restores that are only a test: the copy runs, nobody else notices it, and nothing of it stays."""
    reset("dst")
    on("dst", "mkdir", "-p", "/srv/grow")
    on("dst", "sh", "-c", "cat > /srv/grow/compose.yml", inp=(GROW + "volumes: { gdb: {}, gweb: {} }\n").encode())
    docker("dst", "compose", "-f", "/srv/grow/compose.yml", "up", "-d", "--wait")
    # Says whether it can see anything outside its network, then goes on. Fails without its file.
    talk = "cat /data/x || exit 3; ip route | grep -q default && touch /data/online; sleep infinity"
    docker("dst", "run", "-d", "--init", "--name", "notes", "-p", "7070:70", "-v", "notes:/data", "alpine:3.19", "sh", "-c", f"echo y > /data/x; {talk}")
    docker("dst", "run", "-d", "--init", "--name", "late", "-v", "late:/data", "-v", "/var/run/docker.sock:/var/run/docker.sock", "alpine:3.19", "sh", "-c", "[ -S /var/run/docker.sock ] || { sleep 7; exit 4; }; sleep infinity")
    r = api("dst", "POST", "/api/backup/stack?sync=1", {"stack": "grow", "containers": ["grow-db-1", "grow-web-1"]})
    stack = r["archive_name"]
    notes, late = back_up("notes")["archive_name"], back_up("late")["archive_name"]
    before = everything()

    seen = []
    def look_on():
        while not seen or seen[-1] != "end":
            try:
                out = docker("dst", "ps", "--filter", "label=ddd.drill", "--format", "{{.Names}}|{{.Ports}}|{{.Networks}}").split("\n")
                seen.extend(o for o in out if o and o not in seen)
                if any(o.startswith("notes-ddd-test") for o in out) and "route" not in " ".join(seen):
                    seen.append("route:" + docker("dst", "exec", "notes-ddd-test", "ip", "route"))
                    seen.append("listed:" + str("ddd-test" in json.dumps(api("dst", "GET", "/api/containers"))))
            except Exception:
                pass
            time.sleep(0.3)
    host = HERE.host
    def looker():
        HERE.host, HERE.out = host, []
        look_on()
    t = threading.Thread(target=looker)
    t.start()
    j = drill_now(notes)
    seen.append("end"); t.join()
    check("a good backup passes", j["status"] == "done", j)
    check("the copy has a network of its own and no ports", any(s.startswith("notes-ddd-test|") and s.endswith("|notes-ddd-test") and "->" not in s for s in seen), seen)
    check("it cannot reach anything outside", any(s.startswith("route:") and "default" not in s for s in seen), seen)
    check("and does not show up in the list of containers", "listed:False" in seen, seen)
    expect("nothing stays, and the originals run on", everything(), before)

    j = drill_now(stack)
    check("a stack with a database passes", j["status"] == "done", j)
    expect("nothing of it stays either", everything(), before)
    d = {x["target"]: x for x in api("dst", "GET", "/api/drills")["drills"]}
    check("the result says how they did", d["grow"]["ok"] and "grow-db-1-ddd-test is healthy" in d["grow"]["message"], d)

    j = drill_now(late)
    check("a copy that gives up after a while fails", j["status"] == "failed" and ("exit code 4" in j["error"] or "restarting" in j["error"]), j)
    expect("and is removed as well", everything(), before)
    check("a test by hand is no lasting problem", api("dst", "GET", "/api/health")["backups_ok"])

    # On its own, for everything but what is left out
    r = api("dst", "POST", "/api/settings", {"default_compression_level": 6, "drill_every_days": 7, "drill_skip": ["late"], "drill_internet": True})
    check("settings are saved", r.get("ok"), r)
    check("what failed is named, unless it is left out", api("dst", "GET", "/api/health")["backups_ok"])
    kept = json.loads(meta(".ddd/drills.json"))
    for x in kept:
        x["at_epoch"] = 5 if x["target"] == "notes" else x["at_epoch"]
    docker("dst", "stop", "ddd")
    meta(".ddd/drills.json", json.dumps(kept))
    # A drill that was cut off
    docker("dst", "volume", "create", "--label", "ddd.drill=true", "left-behind")
    docker("dst", "start", "ddd")
    wait("DDD again", lambda: api("dst", "GET", "/api/health").get("ok"))
    check("what a drill left behind goes at the start", "left-behind" not in docker("dst", "volume", "ls", "-q"))
    wait("the regular test", lambda: [x for x in api("dst", "GET", "/api/drills")["drills"] if x["target"] == "notes" and x["ok"] and x["at_epoch"] > 5], 120)
    expect("only what was due was tested", [(e["target"], e["ok"]) for e in api("dst", "GET", "/api/history")["history"] if e["kind"] == "drill"], [("notes", True), ("grow", True), ("late", False), ("notes", True)])
    api("dst", "POST", "/api/settings", {"default_compression_level": 6, "drill_skip": []})
    h = api("dst", "GET", "/api/health")
    check("a failed test is a problem while tests are on", len(h["problems"]) == 1 and "'late'" in h["problems"][0], h["problems"])
    api("dst", "POST", "/api/settings", {"default_compression_level": 6, "drill_every_days": 0})

    # The same from the command line, for the server that runs
    def ddd(*args):
        p = subprocess.run(["docker", "exec", f"ddd-drill-{real('dst')}", "docker", "exec", "ddd", "/ddd", *args], capture_output=True, text=True, encoding="utf-8")
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    before = everything()
    code, out, err = ddd("drill", "run", "container:notes")
    check("ddd drill run tests the newest backup of a container", code == 0 and "can be restored" in out and notes in out, (code, out, err))
    code, out, err = ddd("drill", "run", late)
    check("and says with its exit code that one failed", code == 1 and "failed" in err, (code, out, err))
    expect("nothing of them stays", everything(), before)
    code, out, err = ddd("drill", "set", "--days", "30", "--skip", "late")
    s = api("dst", "GET", "/api/settings")["settings"]
    check("ddd drill set reaches the server", code == 0 and s["drill_every_days"] == 30 and s["drill_skip"] == ["late"], (code, out, err, s))
    expect("nothing stays at the end", everything()[1:], before[1:])


def scenario_patterns():
    """Files that stay out by a pattern: of a container, of a job, in small backups, and never those of a database."""
    reset("dst")
    docker("dst", "run", "-d", "--init", "--name", "app", "-v", "app:/data", "-v", "logs:/data/logs", "alpine:3.19", "sleep", "infinity")
    inside = lambda text: docker("dst", "exec", "app", "sh", "-c", text)
    inside("cd /data; mkdir -p cache/deep level a/node_modules/x; chown 33:33 cache; chmod 750 cache; echo 1 > keep; echo 2 > app.log; echo 3 > cache/deep/x; echo 4 > a/node_modules/x/y; echo 5 > logs/z; echo 6 > level/CURRENT; echo 7 > level/MANIFEST-000001; echo 8 > level/000003.log")
    save = lambda target, out: api("dst", "POST", "/api/container-settings", {"target": target, "leave_out": out})
    for bad in ("*", "../x", "!keep"):
        check(f"a pattern that cannot be meant is refused: {bad}", not save("container:app", [bad]).get("ok"))
    full = back_up("app")
    expect("a full one before", full["backup_scope"], "full")
    save("container:app", ["cache/", "*.log"])
    r = back_up("app")
    check("two things stay out", r["left_out"] == 2 and r["backup_scope"] == "custom" and r["status"] == "complete", r)
    small = back_up("app", style="changes")
    check("a small backup leaves them out too, and builds on the newest", (small["left_out"], small["base"]) == (2, r["archive_name"]), (small["left_out"], small["base"]))
    sid = save_job(name="Tidy", target_kind="container", target_name="app", leave_out=["node_modules/", "app:/data/logs"])
    expect("a job with more of them", run_job(sid)["status"], "done")
    third = max(archives(), key=lambda a: a["modified_epoch"])["filename"]
    for archive, files in ((r["archive_name"], "a/node_modules/x/y cache keep level/000003.log level/CURRENT level/MANIFEST-000001 logs/z"),
                           (small["archive_name"], "a/node_modules/x/y cache keep level/000003.log level/CURRENT level/MANIFEST-000001 logs/z"),
                           (third, "a/node_modules cache keep level/000003.log level/CURRENT level/MANIFEST-000001")):
        docker("dst", "rm", "-f", "app")
        docker("dst", "volume", "rm", "app", "logs")
        check("it restores", restore(archive).get("ok"))
        expect("with everything else", inside("cd /data; find . \\( -type f -o -type d -empty \\) ! -path ./logs | sed 's#^./##' | sort | tr '\\n' ' '"), files)
        expect("and the empty folder as it was", inside("stat -c '%u:%g %a' /data/cache"), "33:33 750")

    docker("dst", "run", "-d", "--name", "pg", "-e", "POSTGRES_PASSWORD=x", "-v", "pg:/var/lib/postgresql/data", "-v", "pgx:/extra", "postgres:15-alpine")
    wait("Postgres", lambda: docker("dst", "exec", "pg", "psql", "-U", "postgres", "-h", "127.0.0.1", "-c", "select 1", check=False).count("row"))
    docker("dst", "exec", "pg", "sh", "-c", "mkdir /extra/base; echo x > /extra/base/x")
    save("container:pg", ["base/", "pg_wal/", "/var/lib/postgresql/data/global"])
    r = back_up("pg")
    check("the files of a database stay in, others go", r["left_out"] == 1 and r["status"] == "complete", r)


def scenario_config():
    """The jobs and settings: as a file, over the command line, and from the bucket on a computer that has nothing."""
    reset("dst")
    need("dst", MINIO)
    need("dst", MC)
    make_certs()
    on("dst", "sh", "-c", "mkdir -p /srv/certs/minio; cd /srv/certs; cp good.crt minio/public.crt; cp good.key minio/private.key")
    docker("dst", "network", "create", "lan")
    docker("dst", "run", "-d", "--name", "world", "--network", "lan", "--user", "0", "-v", "s3:/data", "-v", "/srv/certs/minio:/c:ro",
           "-e", "MINIO_ROOT_USER=root", "-e", "MINIO_ROOT_PASSWORD=rootpassword", MINIO, "server", "/data", "--certs-dir", "/c", "--address", ":443")
    mc = lambda *a, check=True: docker("dst", "run", "--rm", "--network", "lan", "-e", "MC_HOST_s=https://root:rootpassword@world", MC, "--insecure", *a, check=check)
    wait("MinIO", lambda: "vault" in mc("mb", "--with-lock", "s/vault"), 30)
    away = ("--network", "lan", "-v", "/srv/certs/ca.crt:/ca.crt:ro", "-e", "DDD_CA_FILE=/ca.crt", "-e", "DDD_S3_ENDPOINT=https://world", "-e", "DDD_S3_BUCKET=vault", "-e", "DDD_S3_ACCESS_KEY=root", "-e", "DDD_S3_SECRET_KEY=rootpassword")
    configs = lambda: api("dst", "GET", "/api/offsite")["offsite"]["configs"]
    jobs = lambda: {s["name"]: s for s in api("dst", "GET", "/api/schedules")["schedules"]}
    HOOK, TOPIC = "https://hc-ping.com/0000-monitor-secret", "http://world:8000/secret-topic"

    ddd_with(*away, "-e", f"DDD_ENCRYPTION_KEY={AGE_KEY}", "-e", "DDD_API_TOKEN=full", "-e", "DDD_READONLY_TOKEN=look", "-e", "DDD_PASSWORD=long password")
    time.sleep(1)
    def asks(token, method, path, body=None):
        r = urllib.request.Request(f"http://127.0.0.1:{HOSTS[real('dst')]}{path}", method=method, data=None if body is None else json.dumps(body).encode(), headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(r, timeout=60) as f: return f.status, f.read().decode()
        except urllib.error.HTTPError as e: return e.code, e.read().decode()
    ask = lambda method, path, body=None: json.loads(asks("full", method, path, body)[1])
    ask("POST", "/api/schedules", {"id": "", "name": "Night", "target_kind": "all", "schedule": "0 3 1 1 *", "ping_url": HOOK, "leave_out": ["cache/"]})
    ask("POST", "/api/container-settings", {"target": "container:notes", "quiesce_mode": "stop"})
    ask("POST", "/api/settings", {"notify_url": TOPIC, "notify_auth": "user:login-secret", "drill_every_days": 90})
    hidden = ("monitor-secret", "secret-topic", "login-secret")
    for token in ("look", "full"):
        code, text = asks(token, "GET", "/api/config/export")
        check(f"the open file holds no secret ({token})", code == 200 and "Night" in text and not any(h in text for h in hidden), text[:300])
    for path, body in (("/api/config/export", {"secrets": True}), ("/api/config/import", {"content": text}), ("/api/config/import", {"content": text, "dry_run": True})):
        expect(f"a read-only token may not {path}", asks("look", "POST", path, body)[0], 403)
    expect("nor anybody without a login", asks("wrong", "GET", "/api/config/export")[0], 401)
    sealed = ask("POST", "/api/config/export", {"secrets": True})
    check("a file with secrets is encrypted", sealed["encrypted"] and sealed["content"].startswith("-----BEGIN AGE") and not any(h in sealed["content"] for h in hidden))
    held = lambda: ask("GET", "/api/offsite")["offsite"]["configs"]
    wait("the copy in the bucket", held, 60)
    first = held()[0]["name"]
    body = mc("cat", f"s/vault/ddd/{first}")
    check("it is encrypted as well", first.endswith(".json.age") and body.startswith("-----BEGIN AGE"), body[:80])
    time.sleep(35)
    expect("one copy as long as nothing changes", len(held()), 1)
    ask("POST", "/api/container-settings", {"target": "stack:shop", "include_image": "never"})
    wait("a second one after a change", lambda: len(held()) == 2, 60)

    # The computer burns down
    docker("dst", "rm", "-f", "ddd")
    docker("dst", "volume", "rm", "ddd_backups")
    ddd_with(*away, "-e", f"DDD_ENCRYPTION_KEY={AGE_KEY}")
    wait("the new one looks into the bucket", lambda: len(configs()) == 2, 30)
    time.sleep(20)
    expect("an empty DDD adds no empty copy", len(configs()), 2)
    newest = configs()[0]["name"]
    r = api("dst", "POST", "/api/config/import", {"offsite": newest, "dry_run": True})
    check("a look at it changes nothing", r["ok"] and r["added"] == ["Night"] and not jobs(), r)
    r = docker("dst", "exec", "ddd", "/ddd", "config", "import", "--from-offsite")
    check("one command brings it back", "1 new job" in r and newest in r, r)
    s = api("dst", "GET", "/api/settings")["settings"]
    check("with everything", jobs()["Night"]["ping_url"] == HOOK and jobs()["Night"]["leave_out"] == ["cache/"] and s["notify_url"] == TOPIC and s["drill_every_days"] == 90, (jobs(), s))
    expect("also for containers", {c["target"] for c in api("dst", "GET", "/api/container-settings")["settings"]}, {"container:notes", "stack:shop"})
    check("the login is there, and not shown", s["notify_auth"] == "********" and "login-secret" in meta(".ddd/settings.json"))
    check("no job started by that", not jobs()["Night"]["last_status"])

    # A file without secrets keeps the ones that are here
    plain = docker("dst", "exec", "ddd", "/ddd", "config", "export")
    check("the command shows no secret", not any(h in plain for h in hidden), plain[:300])
    docker("dst", "exec", "-i", "ddd", "/ddd", "config", "import", "-", inp=plain.replace("Night", "Later").encode())
    check("the same job gets its new name", list(jobs()) == ["Later"] and jobs()["Later"]["ping_url"] == HOOK, jobs())
    for bad in ("nonsense", '{"ddd_config":1,"jobs":[{"id":"x","target_kind":"all","schedule":"never"}]}', plain.replace('"drill_every_days":90', '"drill_every_days":99999')):
        check("a file with a mistake changes nothing", not api("dst", "POST", "/api/config/import", {"content": bad}).get("ok") and list(jobs()) == ["Later"])
    ddd_with()
    check("without the key the file does not open", "encrypted" in api("dst", "POST", "/api/config/import", {"content": sealed["content"]})["error"])


def scenario_sandbox_lifecycle():
    """Sandbox clone labels, skipping clones in 'all' jobs, clean removal, Annotations/Propagation, and upload timestamps."""
    reset("dst")
    need("dst", "alpine:3.19")
    on("dst", "sh", "-c", "mkdir -p /srv/prop/mount && echo prop-ok > /srv/prop/mount/f.txt")
    # 1. Container with OCI Annotations + rslave bind propagation + named volume
    docker("dst", "run", "-d", "--name", "ann-app",
           "--annotation", "com.example.tier=storage",
           "-v", "ann_vol:/vol",
           "-v", "/srv/prop/mount:/mnt/p:rw,rslave",
           "alpine:3.19", "sleep", "infinity")
    docker("dst", "exec", "ann-app", "sh", "-c", "echo live-data > /vol/data.txt")

    # Back up ann-app
    j = api("dst", "POST", "/api/backup/container", {"container": "ann-app", "scope": "full"})
    check("backup of ann-app accepted", bool(j.get("job_id")), j)
    wait("ann-app backup", lambda: api("dst", "GET", f"/api/jobs/{j['job_id']}").get("job", {}).get("status") == "done")
    res = json.loads(api("dst", "GET", f"/api/jobs/{j['job_id']}")["job"]["result_json"])
    arc = res["archive_name"]
    check("ann-app archive created", res.get("ok") and arc.startswith("ann-app_"), res)

    # Verify Golden Record captured Annotations and propagation
    ins = api("dst", "GET", f"/api/backups/{urllib.parse.quote(arc)}/inspect")
    gr = json.loads(ins["scan"]["golden_record_json"])
    check("Golden Record captured Annotations", gr["host_config"]["docker"].get("Annotations", {}).get("com.example.tier") == "storage", gr["host_config"].get("docker"))
    bind_m = [m for m in gr["host_config"]["mounts"] if m["destination"] == "/mnt/p"]
    check("Golden Record captured rslave propagation", len(bind_m) == 1 and bind_m[0].get("propagation") == "rslave", bind_m)

    # 2. Boot sandbox clone of ann-app
    rj = api("dst", "POST", "/api/restore/execute", {"archive_filename": arc, "mode": "sandbox", "target_name": "ann-app-clone"})
    wait("ann-app clone", lambda: api("dst", "GET", f"/api/jobs/{rj['job_id']}").get("job", {}).get("status") == "done")
    rres = json.loads(api("dst", "GET", f"/api/jobs/{rj['job_id']}")["job"]["result_json"])
    sid = rres.get("sandbox_id", "")
    check("sandbox clone returned sandbox_id", rres.get("ok") and sid.startswith("sb-"), rres)

    # Verify container & volume labels, and propagation stripped on clone
    c_lbl = docker("dst", "inspect", "-f", "{{index .Config.Labels \"ddd.sandbox\"}}", "ann-app-clone")
    expect("clone container carries ddd.sandbox label", c_lbl, sid)
    v_name = rres["restored_volumes"][0]
    v_lbl = docker("dst", "volume", "inspect", "-f", "{{index .Labels \"ddd.sandbox\"}}", v_name)
    expect("clone volume carries ddd.sandbox label", v_lbl, sid)
    cont_list = api("dst", "GET", "/api/containers")["standalone"]
    clone_info = [c for c in cont_list if c["name"] == "ann-app-clone"]
    check("discovery exposes sandbox_id", len(clone_info) == 1 and clone_info[0].get("sandbox_id") == sid, clone_info)

    # 3. 'All containers' job skips sandbox clone
    sch = api("dst", "POST", "/api/schedules", {"id": "", "name": "AllTest", "target_kind": "all", "schedule": "24h", "keep_last": 5})
    check("all-containers schedule saved", sch.get("ok"), sch)
    sch_id = sch.get("schedule", {}).get("id") or sch.get("id")
    run = api("dst", "POST", f"/api/schedules/{sch_id}/run")
    wait("all-containers run", lambda: api("dst", "GET", f"/api/jobs/{run['job_id']}").get("job", {}).get("status") == "done")
    bks = [b["target_name"] for b in api("dst", "GET", "/api/backups")["archives"]]
    check("all-containers job backed up ann-app and skipped ann-app-clone", "ann-app" in bks and "ann-app-clone" not in bks, bks)

    # 4. Remove sandbox clone via API — original untouched
    rm = api("dst", "POST", "/api/sandbox/remove", {"sandbox_id": sid, "name": "ann-app-clone"})
    check("sandbox remove succeeded", rm.get("ok") and rm.get("removed_containers") == 1 and rm.get("removed_volumes", 0) >= 1, rm)
    check("clone container gone", not docker("dst", "ps", "-aq", "-f", "name=^ann-app-clone$"))
    check("clone volume gone", not docker("dst", "volume", "ls", "-q", "-f", f"name=^{v_name}$"))
    expect("original container still intact", docker("dst", "exec", "ann-app", "cat", "/vol/data.txt"), "live-data")

    # 5. Direct restore preserves Annotations and rslave propagation
    docker("dst", "rm", "-f", "ann-app")
    dj = api("dst", "POST", "/api/restore/execute", {"archive_filename": arc, "mode": "direct", "replace_folders": True})
    wait("ann-app direct", lambda: api("dst", "GET", f"/api/jobs/{dj['job_id']}").get("job", {}).get("status") == "done")
    dres = json.loads(api("dst", "GET", f"/api/jobs/{dj['job_id']}")["job"]["result_json"])
    check("direct restore succeeded", dres.get("ok"), dres)
    insp_direct = json.loads(docker("dst", "inspect", "ann-app"))[0]
    check("direct restore kept Annotations", (insp_direct.get("HostConfig", {}).get("Annotations") or {}).get("com.example.tier") == "storage", insp_direct.get("HostConfig", {}).get("Annotations"))
    m_direct = [m for m in insp_direct.get("Mounts", []) if m.get("Destination") == "/mnt/p"]
    check("direct restore kept rslave propagation", len(m_direct) == 1 and m_direct[0].get("Propagation") == "rslave", m_direct)

    # 6. Re-uploading an older archive preserves its filename creation timestamp and sorts behind newer backups
    with urllib.request.urlopen(f"http://127.0.0.1:{HOSTS[real('dst')]}/api/backups/{urllib.parse.quote(arc)}/download", timeout=30) as r:
        arc_bytes = r.read()
    old_name = "ann-app_1700000100.tar.gz"
    up = api("dst", "POST", f"/api/backups/upload?filename={old_name}", raw=arc_bytes)
    check("older archive uploaded", up.get("ok"), up)
    ann_bks = [b for b in api("dst", "GET", "/api/backups")["archives"] if b["target_name"] == "ann-app"]
    check("older re-uploaded archive sorts behind newer backup with true epoch",
          len(ann_bks) >= 2 and ann_bks[-1]["filename"] == old_name and ann_bks[-1]["modified_epoch"] == 1700000100 and ann_bks[0]["modified_epoch"] > 1700000100,
          [(b["filename"], b["modified_epoch"]) for b in ann_bks])


NEEDS = {"connections": "", "sandbox_lifecycle": "", "metrics": "", "hooks": "", "webdav": "", "config": "", "patterns": "", "rehearsal": "", "rot": "", "cli": "", "files": "", "files_encrypted": "", "offsite": "", "ages": "", "encrypted": "", "messages": "", "failed_dump": "", "retries": "", "unmounted": "", "mcp": "", "changes": "", "changes_stack": "", "jobs": "", "small_databases": "", "mongo": "", "makers": "", "versions": "", "own_image": "", "beside": None, "db_choice": None, "direct": "stack", "sandbox": "stack", "compose": "stack", "single": None, "single_compose": "web", "again": "web",
         "moved": "web", "nested": None, "pick": None, "app_folder": "", "network_drive": "", "live_drive": "", "inside": "", "db_part": "", "db_folder": "", "db_twice": "", "db_twice_volumes": "", "db_helper": "", "db_helper_above": "", "db_helper_late": "", "db_helper_version": "", "db_helper_undone": "", "db_helper_twice": "", "left_out": ""}


# None: works with the archives of the shared stack; "": brings everything itself; else the archive to carry over.


def pick_shard(names, spec):
    """Partition scenario names across N shards ('i/N', 1-indexed) with zero overlap.
    Shared-stack scenarios (NEEDS != '') stay together in shard 1 so shards 2..N skip backup().
    """
    if not spec:
        return list(names)
    idx_s, total_s = spec.split("/", 1)
    idx, total = int(idx_s), int(total_s)
    if total < 1 or idx < 1 or idx > total:
        raise ValueError(f"invalid DDD_DRILL_SHARD={spec!r}")
    if total == 1:
        return list(names)
    shared = [n for n in names if NEEDS[n] != ""]
    solo = [n for n in names if NEEDS[n] == ""]
    buckets = [list(shared)] + [[] for _ in range(total - 1)]
    # Account for the shared backup() setup cost on shard 1 when balancing solo scenarios.
    bias = 3 if shared else 0
    for name in solo:
        target = min(range(total), key=lambda b: (len(buckets[b]) + (bias if b == 0 else 0), b))
        buckets[target].append(name)
    return buckets[idx - 1]


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "down":
        for h in HOSTS:
            sh("docker", "rm", "-fv", f"ddd-drill-{h}", check=False)
        return 0
    parallel(*(lambda h=h: up_host(h) for h in HOSTS))
    if cmd == "up":
        return 0
    t0 = time.time()
    shard = os.environ.get("DDD_DRILL_SHARD", "").strip()
    todo = sys.argv[2:] or pick_shard(list(NEEDS), shard)
    if shard and not sys.argv[2:]:
        print(f"== restore_drill shard {shard}: {len(todo)} scenarios ==", flush=True)
    if any(NEEDS[n] != "" for n in todo):
        backup()
    lock = threading.Lock()

    def work(host):
        HERE.host = host
        while True:
            with lock:
                if not todo:
                    return
                name = todo.pop(0)
            HERE.out = []
            t1 = time.time()
            try:
                if NEEDS[name]:
                    reset("dst")
                    transfer(ARCHIVES[NEEDS[name]])
                globals()[f"scenario_{name}"]()
            except Exception as e:
                check(f"{name} ran to the end", False, e)
            with lock:
                print(f"== {name}   [{time.time() - t1:.0f} s]", *HERE.out, sep="\n", flush=True)

    parallel(*(lambda h=h: work(h) for h in HOSTS if h != "src"))
    bad = [n for n, ok in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(bad)} of {len(RESULTS)} checks passed in {time.time() - t0:.0f} s")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
