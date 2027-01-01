#!/usr/bin/env python3
"""Cases that seldom happen and must not cost a backup: a full disk, a drive that goes away while DDD runs, a changed
encryption key, newer MySQL and MariaDB servers, databases whose dump does not have everything, containers that somebody
starts in the middle of their backup, folders of DDD on several drives, and the image for ARM.

Each case has a throwaway Docker host of its own (`ddd-edge-<case>`), and they run side by side.

    docker build -t ddd:drill -f blood/Dockerfile blood
    python blood/drill/edge_checks.py [disk target_disk drive key mysql80 mysql84 mariadb11 arm64 held lone_file deep one_login
                                       postgres_tls standalone_mongo locked_tables split upgrade]

`arm64` needs an image for ARM (DDD_ARM_IMAGE, otherwise ddd:drill-arm64) and a computer that can run it, also emulated.
"""
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

IMAGE = os.environ.get("DDD_IMAGE", "ddd:drill")
ARM_IMAGE = os.environ.get("DDD_ARM_IMAGE", "ddd:drill-arm64")
RESULTS = []
PRINTING = threading.Lock()


def sh(*cmd, inp=None, check=True):
    p = subprocess.run(cmd, input=inp, capture_output=True)
    out = p.stdout.decode(errors="replace")
    if check and p.returncode:
        raise RuntimeError(f"{' '.join(cmd)[:300]}\n{out}{p.stderr.decode(errors='replace')}")
    return out.strip()


def wait(what, fn, secs=90):
    end = time.time() + secs
    while time.time() < end:
        try:
            if fn():
                return
        except Exception:
            pass
        time.sleep(0.3)
    raise RuntimeError(f"timed out waiting for {what}")


class Host:
    """A Docker host with DDD on it."""

    def __init__(self, case, port, images):
        self.name, self.port, self.out, self.image = f"ddd-edge-{case}", port, [], images[0]
        sh("docker", "rm", "-fv", self.name, check=False)
        sh("docker", "run", "-d", "--privileged", "--name", self.name, "-p", f"127.0.0.1:{port}:8080",
           "docker:dind", "dockerd", "--host=unix:///var/run/docker.sock")
        wait("dockerd", lambda: self.docker("version"))
        for img in images:
            if not sh("docker", "images", "-q", img):
                sh("docker", "pull", "-q", img)
            save = subprocess.Popen(["docker", "save", img], stdout=subprocess.PIPE)
            subprocess.run(["docker", "exec", "-i", self.name, "docker", "load"], stdin=save.stdout, check=True, capture_output=True)
            save.wait()

    def on(self, script, check=True, inp=None):
        return sh("docker", "exec", "-i", self.name, "sh", "-c", script, check=check, inp=inp)

    def docker(self, *args, check=True, inp=None):
        return sh("docker", "exec", "-i", self.name, "docker", *args, check=check, inp=inp)

    def ddd(self, *more, backups="ddd_backups"):
        self.start("-v", f"{backups}:/backups", *more)

    def start(self, *more):
        """DDD with exactly these mounts, besides the socket."""
        self.docker("rm", "-f", "ddd", check=False)
        self.docker("run", "-d", "--name", "ddd", "-p", "8080:8080", "-v", "/var/run/docker.sock:/var/run/docker.sock",
                    "-e", "DDD_AUTH=off", *more, self.image)
        self.up()

    def up(self):
        wait("DDD", lambda: self.api("GET", "/api/health").get("ok"))

    def api(self, method, path, body=None, raw=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, method=method, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=600) as r:
                out = r.read()
        except urllib.error.HTTPError as e:
            out = e.read()
        try:
            return json.loads(out)
        except ValueError:
            return out

    def check(self, name, ok, detail=""):
        RESULTS.append((f"{self.name}: {name}", bool(ok)))
        self.out.append(("  ok    " if ok else "  FAIL  ") + name + ("" if ok else f"   <- {str(detail)[:900]}"))

    def expect(self, name, got, want):
        self.check(name, got == want, f"got {got!r}, expected {want!r}")

    def back_up(self, name, **options):
        return self.api("POST", "/api/backup/container?sync=1", {"container": name, **options})

    def restore(self, archive, **options):
        """In place of the container, which is moved out of the way, and goes on when nothing came of it."""
        name = archive.split("_")[0]
        there = self.state(name)
        if there:
            self.docker("stop", "-t", "60", name)
            self.docker("rename", name, f"{name}-was")
        r = self.api("POST", "/api/restore/execute?sync=1", {"archive_filename": archive, "mode": "direct", **options})
        if there and r.get("ok"):
            self.docker("rm", "-f", f"{name}-was")
        elif there:
            self.docker("rename", f"{name}-was", name)
            self.docker("start", name)
        return r

    def look(self, archive):
        r = self.api("GET", f"/api/backups/{archive}/inspect")
        return r.get("scan", r)

    def app(self, name, where, *more):
        self.docker("run", "-d", "--init", "--name", name, "-v", f"{where}:/data", *more, "alpine:3.19", "sleep", "infinity")

    def inside(self, name, script, check=True):
        return self.docker("exec", name, "sh", "-c", script, check=check)

    def state(self, name):
        return self.docker("inspect", "-f", "{{.State.Running}} {{.State.Paused}}", name, check=False)

    def workers(self):
        return self.docker("ps", "-aq", "-f", "name=ddd-worker")

    def helpers_gone(self):
        """A worker may take a moment to be removed."""
        try:
            wait("no workers", lambda: not self.workers(), 15)
        except RuntimeError:
            pass
        self.expect("no worker is left over", self.workers(), "")


def left_overs(h, folder):
    return h.on(f"find {folder} -name '*.tmp' -o -name '.staging*' -o -name '*.part' -o -name '*.uploading'")


def case_disk(h):
    """The disk with the backups fills up."""
    h.on("mkdir -p /srv/small; mount -t tmpfs -o size=64m tmpfs /srv/small")
    h.ddd(backups="/srv/small")
    h.app("little", "little")
    h.app("big", "big")
    h.inside("little", "head -c 2000000 /dev/urandom > /data/f")
    h.inside("big", "head -c 90000000 /dev/urandom > /data/f")
    good = h.back_up("little")
    h.check("a small backup fits", good.get("ok"), good)
    job = h.api("POST", "/api/schedules", {"id": "", "name": "Nightly", "target_kind": "list", "targets": ["container:big"], "schedule": "24h", "keep_last": 5})
    h.check("a job is saved", job.get("ok"), job)
    had = h.on("ls /srv/small")

    for how in ("pause", "stop", "live"):
        r = h.back_up("big", quiesce=how)
        h.check(f"{how}: a backup that does not fit fails", not r.get("ok"), r)
        h.check(f"{how}: and says that the disk is full", any(w in r.get("error", "").lower() for w in ("space", "full")), r.get("error"))
        wait("the container", lambda: h.state("big") == "true false", 20)
        h.expect(f"{how}: the container runs again", h.state("big"), "true false")
        h.expect(f"{how}: no archive is left", h.on("ls /srv/small"), had)
        h.expect(f"{how}: nor a part of one", left_overs(h, "/srv/small"), "")
    h.check("DDD tells about the failure", any(e["target"] == "big" and not e["ok"] and "full" in e["message"] for e in h.api("GET", "/api/history").get("history", [])), h.api("GET", "/api/history"))

    # The archive of a service fits, the bundle with it does not.
    h.app("mid-web", "mid", "--label", "com.docker.compose.project=mid", "--label", "com.docker.compose.service=web")
    h.inside("mid-web", "head -c 35000000 /dev/urandom > /data/f")
    r = h.api("POST", "/api/backup/stack?sync=1", {"stack": "mid", "containers": ["mid-web"]})
    h.check("a stack that does not fit fails and says that the disk is full", not r.get("ok") and "bundle" in r.get("error", "") and "full" in r["error"], r)
    h.expect("nothing is left of it", h.on("ls /srv/small"), had)

    # Not one byte is free any more.
    h.on("dd if=/dev/zero of=/srv/small/filler bs=4k 2>/dev/null; true")
    h.expect("the disk is full", h.on("df -k /srv/small | tail -1 | awk '{print $4}'"), "0")
    h.up()
    r = h.api("POST", "/api/schedules", {"id": "", "name": "Second", "target_kind": "list", "targets": ["container:little"], "schedule": "24h", "keep_last": 5})
    h.check("a job that cannot be saved is refused", not r.get("ok") and r.get("error"), r)
    r = h.back_up("little")
    h.check("no backup on a full disk", not r.get("ok") and any(w in r.get("error", "").lower() for w in ("space", "full")), r.get("error"))
    r = h.api("POST", "/api/backups/upload?filename=other.tar.gz", raw=os.urandom(3_000_000))
    h.check("no upload on a full disk", not r.get("ok") and "space" in r.get("error", ""), r)
    h.check("an archive can still be read", h.look(good["archive_name"]).get("ok"), h.look(good["archive_name"]))
    h.docker("restart", "ddd")
    h.up()
    h.expect("after a restart its job is there", [s["name"] for s in h.api("GET", "/api/schedules")["schedules"]], ["Nightly"])
    h.expect("the saved jobs can be read", [s["name"] for s in json.loads(h.on("cat /srv/small/.ddd/schedules.json"))], ["Nightly"])
    before = h.inside("little", "sha256sum /data/f")
    h.inside("little", "echo x > /data/f")
    r = h.restore(good["archive_name"])
    h.check("a restore works with a full backup disk, or refuses and changes nothing",
            h.inside("little", "sha256sum /data/f") == before if r.get("ok") else h.inside("little", "cat /data/f") == "x", r)
    h.check("and tells which", r.get("ok") or any(w in r.get("error", "").lower() for w in ("space", "full")), r.get("error"))
    h.out.append(f"        the restore said: {r.get('ok')} {r.get('error')} {r.get('warnings')}")

    h.on("rm /srv/small/filler")
    h.inside("big", "head -c 3000000 /dev/urandom > /data/f")
    r = h.back_up("big")
    h.check("with space again a backup works", r.get("ok") and h.look(r["archive_name"]).get("ok"), r)
    r = h.restore(good["archive_name"])
    h.check("and so does a restore", r.get("ok") and h.inside("little", "sha256sum /data/f") == before, r)
    h.expect("nothing is left over", left_overs(h, "/srv/small"), "")
    h.helpers_gone()


def case_target_disk(h):
    """The disk that a restore writes to fills up. What was there before must stay."""
    h.on("mkdir -p /srv/app; mount -t tmpfs -o size=48m tmpfs /srv/app; df /srv/app")
    h.ddd()
    h.app("app", "/srv/app")
    h.app("vol", "vol")
    h.inside("app", "head -c 30000000 /dev/urandom > /data/f; mkdir /data/d; echo old > /data/d/note")
    r = h.back_up("app")
    h.check("backup", r.get("ok"), r)
    h.inside("app", "echo newer > /data/d/note; head -c 25000000 /dev/urandom > /data/f")
    was = h.inside("app", "find /data -type f | sort | xargs sha256sum")
    x = h.restore(r["archive_name"], replace_folders=True)
    h.check("a restore that does not fit fails", not x.get("ok"), x)
    h.check("and says that the disk is full", any(w in x.get("error", "").lower() for w in ("space", "full")), x.get("error"))
    h.expect("the old files are as they were", h.on("cd /srv/app; find . -type f | sort | xargs sha256sum").replace("./", "/data/"), was)
    h.expect("the container runs on", h.state("app"), "true false")
    h.on("mount -o remount,size=96m tmpfs /srv/app")
    x = h.restore(r["archive_name"], replace_folders=True)
    h.check("with a bigger disk it works", x.get("ok"), x)
    h.expect("and brings the saved files", h.inside("app", "cat /data/d/note"), "old")
    h.expect("nothing else is in the folder", h.on("ls -A /srv/app"), "d\nf")
    h.helpers_gone()


def case_drive(h):
    """The drive with the backups is unmounted while DDD runs. DDD itself still sees it; a new worker does not."""
    h.on("mkdir -p /srv/nas; mount -t tmpfs -o size=200m tmpfs /srv/nas; mkdir -p /srv/keep; mount --bind /srv/nas /srv/keep")
    h.ddd(backups="/srv/nas")
    h.app("note", "note")
    h.inside("note", "echo one > /data/f; head -c 3000000 /dev/urandom > /data/g")
    good = h.back_up("note")
    h.check("backup with the drive", good.get("ok"), good)
    h.on("umount /srv/nas")
    h.expect("the folder below is empty", h.on("ls -A /srv/nas"), "")
    had = h.on("ls /srv/keep")
    for how in ("pause", "stop", "live"):
        r = h.back_up("note", quiesce=how)
        h.check(f"{how}: no backup without the drive", not r.get("ok"), r)
        h.check(f"{how}: and it says why", "not mounted" in r.get("error", "") or "restart DDD" in r.get("error", ""), r.get("error"))
        h.expect(f"{how}: the container runs", h.state("note"), "true false")
    h.expect("nothing is on the computer's own disk", h.on("find /srv/nas -type f"), "")
    h.expect("no half archive is on the drive", h.on("ls /srv/keep"), had)
    h.inside("note", "echo two > /data/f")
    r = h.restore(good["archive_name"])
    h.check("a restore without the drive fails and says why", not r.get("ok") and ("not mounted" in r.get("error", "") or "restart DDD" in r.get("error", "")), r.get("error"))
    h.expect("and changes nothing", h.inside("note", "cat /data/f"), "two")
    r = h.look(good["archive_name"])
    h.check("an archive is not called damaged", h.api("GET", "/api/backups")["verified"].get(good["archive_name"]) is not False, r)
    x = h.api("POST", "/api/restore/files?wait=true", {"archive_filename": good["archive_name"], "paths": ["data/volumes/data/f"], "replace": True})
    h.check("nor can a single file be put back, and it says why", "restart DDD" in json.dumps(x), x)
    h.on("mount --bind /srv/keep /srv/nas")
    r = h.back_up("note")
    h.check("with the same drive back it goes on without a restart", r.get("ok") and h.look(r["archive_name"]).get("ok"), r)
    r = h.restore(good["archive_name"])
    h.check("and restores", r.get("ok") and h.inside("note", "cat /data/f") == "one", r)
    h.expect("nothing is left over", left_overs(h, "/srv/keep"), "")
    h.helpers_gone()


def case_key(h):
    """A new encryption key. The old one stays for the old archives, until it is taken away."""
    def new_key():
        text = h.docker("run", "--rm", h.image, "keygen")
        return next(w for w in text.split() if w.startswith("AGE-SECRET-KEY-1"))
    old, new = new_key(), new_key()
    with_keys = lambda *k: (h.on("mkdir -p /srv/key; cat > /srv/key/key", inp="\n".join(k).encode()), h.ddd("-v", "/srv/key:/key:ro", "-e", "DDD_ENCRYPTION_KEY_FILE=/key/key"))
    h.app("notes", "notes")
    h.inside("notes", "echo one > /data/f; head -c 3000000 /dev/urandom > /data/g")
    h.app("shop-web", "web", "--label", "com.docker.compose.project=shop", "--label", "com.docker.compose.service=web")
    h.inside("shop-web", "echo web > /data/f")
    stack = lambda **o: h.api("POST", "/api/backup/stack?sync=1", {"stack": "shop", "containers": ["shop-web"], **o})
    with_keys(old)
    s = stack()
    h.check("backup of a stack with the old key", s.get("ok"), s)
    a = h.back_up("notes")
    h.check("backup with the old key", a.get("ok"), a)
    was = h.api("GET", "/api/health")["encryption"]

    with_keys(new, old)
    h.check("the new key encrypts", h.api("GET", "/api/health")["encryption"] != was, was)
    h.inside("notes", "echo two > /data/f")
    b = h.back_up("notes", style="changes")
    h.check("a small backup after the change builds on the old one", b.get("ok") and b.get("base") == a["archive_name"], b)
    h.out.append(f"        it builds on: {b.get('base')!r} {b.get('warnings')}")
    t = stack(style="changes")
    h.check("a small one of a stack", t.get("ok") and t.get("base") == s["archive_name"] and h.look(t["archive_name"]).get("ok"), t)
    c = h.back_up("notes")
    h.check("a full one", c.get("ok"), c)
    for n, r in (("old", a), ("small", b), ("full", c)):
        h.check(f"both keys: the {n} one opens", h.look(r["archive_name"]).get("ok"), h.look(r["archive_name"]))
    r = h.restore(a["archive_name"])
    h.check("both keys: the old one is restored", r.get("ok") and h.inside("notes", "cat /data/f") == "one", r)
    r = h.restore(b["archive_name"])
    h.check("both keys: the small one is restored", r.get("ok") and h.inside("notes", "cat /data/f") == "two", r)

    with_keys(new)
    h.check("only the new key: the full one opens", h.look(c["archive_name"]).get("ok"), h.look(c["archive_name"]))
    r = h.restore(c["archive_name"])
    h.check("and is restored", r.get("ok"), r)
    h.inside("notes", "echo three > /data/f")
    for n, r in (("stack", s), ("small stack", t)):
        x = h.look(r["archive_name"])
        h.check(f"only the new key: the {n} is refused with a hint", not x.get("ok") and "key" in json.dumps(x).lower(), x)
    for n, r in (("old", a), ("small", b)):
        x = h.look(r["archive_name"])
        h.check(f"only the new key: the {n} one is refused with a hint", not x.get("ok") and "key" in json.dumps(x).lower(), x)
        x = h.restore(r["archive_name"])
        h.check(f"and not restored ({n})", not x.get("ok") and "key" in x.get("error", "").lower() and h.inside("notes", "cat /data/f") == "three", x)
    d = h.back_up("notes", style="changes")
    h.check("the next small one needs only the new key", d.get("ok") and h.look(d["archive_name"]).get("ok"), d)
    r = h.restore(d["archive_name"])
    h.check("and is restored", r.get("ok") and h.inside("notes", "cat /data/f") == "three", r)
    for path, n in (("/api/restore/stack/preflight", t), ("/api/restore/preflight", b)):
        x = h.api("POST", path, {"archive_filename": n["archive_name"]})
        h.check(f"{path} says that the key is missing", not x.get("ok") and "key" in x.get("error", ""), x)
    h.check("no archive is called damaged", h.api("GET", "/api/health").get("backups_ok"), h.api("GET", "/api/health"))
    # Damage to what is locked can be seen without the key.
    h.docker("run", "--rm", "-v", "ddd_backups:/b", "alpine:3.19", "sh", "-c", f"cp -p /b/{a['archive_name']} /b/kept; truncate -s 1500 /b/{a['archive_name']}")
    x = h.look(b["archive_name"])
    h.check("a small one whose locked full one is cut off is damaged", not x.get("ok") and not x.get("locked") and "not the file" in x.get("error", ""), x)
    h.check("and health says so", not h.api("GET", "/api/health").get("backups_ok"), h.api("GET", "/api/health"))
    h.docker("run", "--rm", "-v", "ddd_backups:/b", "alpine:3.19", "mv", "/b/kept", f"/b/{a['archive_name']}")
    with_keys(old)
    h.check("the new ones do not open with the old key", not h.look(c["archive_name"]).get("ok"), "")
    h.expect("no key is in the backup folder", h.docker("run", "--rm", "-v", "ddd_backups:/b", "alpine:3.19", "sh", "-c", "grep -rl AGE-SECRET /b || true"), "")
    h.helpers_gone()


SHOP = """
create database shop; use shop;
create table people(id int primary key auto_increment, name varchar(50), extra json, photo blob, born date default null) engine=InnoDB default charset=utf8mb4;
insert into people(name, extra, photo) values ('Ada 🦊 Ünï', '{"a": [1, 2]}', x'00ff0a0d27'), ('O''Hara', null, null);
create table orders(id int primary key, who int, foreign key (who) references people(id));
insert into orders values (1, 1);
create view names as select name from people;
create procedure hello() select 'hi' as greeting;
create function twice(n int) returns int deterministic return n * 2;
create trigger shout before insert on people for each row set new.name = upper(new.name);
create event tidy on schedule every 1 day do delete from orders where id < 0;
create user 'app'@'%' identified by 'app-pw'; grant select, insert, execute on shop.* to 'app'@'%';
"""


def database_case(image, client, prefix):
    def case(h):
        """Backup and restore of a server with users, views, routines, triggers and events."""
        def sql(name, q, user="root", pw="root pw\"$x", check=True):
            return h.docker("exec", "-i", "-e", f"MYSQL_PWD={pw}", name, client, f"-u{user}", "-h127.0.0.1", "--default-character-set=utf8mb4", "-N", inp=q.encode(), check=check)

        def is_all_there(name, how):
            wait(name, lambda: sql(name, "select 1") == "1", 180)
            for what, q, want in (
                ("rows", "select name, hex(photo) from shop.people order by id", "Ada 🦊 Ünï\t00FF0A0D27\nO'Hara\tNULL"),
                ("JSON", "select json_extract(extra, '$.a[1]') from shop.people where id = 1", "2"),
                ("orders", "select count(*) from shop.orders", "1"),
                ("the view", "select count(*) from shop.names", "2"),
                ("the procedure", "call shop.hello()", "hi"),
                ("the function", "select shop.twice(21)", "42"),
                ("the event", "select event_name from information_schema.events where event_schema = 'shop'", "tidy"),
            ):
                h.expect(f"{how}: {what}", sql(name, q, check=False), want)
            h.expect(f"{how}: the user and its rights", sql(name, "insert into shop.people(name) values ('eve'); select name from shop.people order by id desc limit 1", "app", "app-pw", check=False), "EVE")
            sql(name, "delete from shop.people where name = 'EVE'")

        h.ddd()
        h.docker("run", "-d", "--name", "db", "-v", "data:/var/lib/mysql", "-e", f"{prefix}_ROOT_PASSWORD=root pw\"$x", image)
        wait("the database", lambda: sql("db", "select 1") == "1", 180)
        sql("db", SHOP)
        r = h.back_up("db")
        h.check("backup", r.get("ok") and r.get("status") == "complete", r)
        h.check("the version is known", r.get("db_version", "").startswith(image.split(":")[1]), r.get("db_version"))
        h.out.append(f"        how: {r.get('db_method')} | {r.get('warnings')}")
        arc = r["archive_name"]
        h.check("the archive is in order", h.look(arc).get("ok"), h.look(arc))
        for source in ("dump", "files"):
            sql("db", "drop database if exists shop; drop user if exists 'app'@'%'")
            x = h.restore(arc, db_source=source)
            h.check(f"restore from the {source}", x.get("ok") and bool(x.get("db_imported")) == (source == "dump"), x)
            is_all_there("db", source)
        h.docker("rm", "-f", "db")
        h.docker("volume", "rm", "data")
        x = h.restore(arc)
        h.check("restore where nothing is", x.get("ok"), x)
        is_all_there("db", "from nothing")
        h.docker("restart", "db")
        is_all_there("db", "after a restart")
        x = h.api("POST", "/api/restore/execute?sync=1", {"archive_filename": arc, "mode": "sandbox", "target_name": "copy"})
        h.check("a copy beside it", x.get("ok"), x)
        is_all_there("copy", "copy")
        h.helpers_gone()
    return case


def case_arm64(h):
    """The image for ARM, usually emulated: a backup, a check and restores, encrypted and not."""
    h.expect("this is the image for ARM", h.docker("image", "inspect", "-f", "{{.Architecture}}", h.image), "arm64")
    key = next(w for w in h.docker("run", "--rm", h.image, "keygen").split() if w.startswith("AGE-SECRET-KEY-1"))
    h.docker("run", "-d", "--name", "pg", "-v", "pg:/var/lib/postgresql/data", "-e", "POSTGRES_PASSWORD=x", "postgres:15-alpine")
    sql = lambda q: h.docker("exec", "pg", "psql", "-h", "127.0.0.1", "-U", "postgres", "-Atc", q, check=False)
    wait("postgres", lambda: sql("select 1") == "1")
    sql("create table t(v text); insert into t values ('saved')")
    h.app("app", "app")
    h.inside("app", "cd /data; head -c 20000000 /dev/urandom > big; seq 200000 > numbers; mkdir d; echo x > 'd/ünï name'; ln -s big link; chown 1000:1001 numbers; chmod 640 numbers")
    facts = "cd /data; find . | sort | xargs -d '\\n' stat -c '%n %a %u:%g %N'; sha256sum big numbers d/*"
    want = h.inside("app", facts)
    for how in ("plain", "encrypted"):
        h.ddd(*(("-e", f"DDD_ENCRYPTION_KEY={key}") if how == "encrypted" else ()))
        r = h.back_up("app")
        h.check(f"{how}: backup", r.get("ok") and r["archive_name"].endswith(".age") == (how == "encrypted"), r)
        h.check(f"{how}: the archive is in order", h.look(r["archive_name"]).get("ok"), h.look(r["archive_name"]))
        h.inside("app", "echo changed > /data/numbers; rm /data/link; echo more > /data/more")
        small = h.back_up("app", style="changes")
        h.check(f"{how}: a small one", small.get("ok") and small.get("base") == r["archive_name"], small)
        x = h.restore(r["archive_name"])
        h.check(f"{how}: restore", x.get("ok"), x)
        h.expect(f"{how}: every file is as it was", h.inside("app", facts), want)
        x = h.restore(small["archive_name"])
        h.check(f"{how}: restore of the small one", x.get("ok") and h.inside("app", "cat /data/numbers /data/more") == "changed\nmore", x)
        h.restore(r["archive_name"])
        p = h.back_up("pg")
        h.check(f"{how}: backup of a database", p.get("ok") and p.get("status") == "complete", p)
        sql("insert into t values ('later')")
        x = h.restore(p["archive_name"], db_source="dump")
        h.check(f"{how}: restore of a database", x.get("ok") and x.get("db_imported"), x)
        wait("postgres", lambda: sql("select 1") == "1")
        h.expect(f"{how}: it has what was saved", sql("select string_agg(v, ',') from t"), "saved")
        if how == "plain":
            for n in (r, small, p):
                h.api("DELETE", f"/api/backups/{n['archive_name']}")
    h.helpers_gone()


def manifest(h, archive):
    return json.loads(h.docker("run", "--rm", "-v", "ddd_backups:/b:ro", "alpine:3.19", "tar", "-xzOf", f"/b/{archive}", "backup_manifest.json"))


def case_held(h):
    """Somebody else starts or unpauses a container in the middle of its backup, or it restarts all the time."""
    h.ddd()
    h.app("app", "app")
    h.inside("app", "head -c 400000000 /dev/urandom > /data/f")
    for how, quiet, act, was in (("stop", "false false", "start", "stopped"), ("pause", "true true", "unpause", "paused")):
        r = h.back_up("app", quiesce=how)
        h.check(f"{how}: a backup that nobody disturbs is complete", r.get("ok") and r.get("status") == "complete", r)
        h.expect(f"{how}: and says how it was made", manifest(h, r["archive_name"])["consistency"], was)
        h.expect(f"{how}: the container runs again", h.state("app"), "true false")
        done = {}
        t = threading.Thread(target=lambda: done.update(h.back_up("app", quiesce=how)))
        t.start()
        wait("the container to stand still", lambda: h.state("app") == quiet, 60)
        wait("the copy to begin", lambda: h.docker("ps", "-q", "-f", "name=ddd-worker"), 60)
        h.docker(act, "app")
        t.join()
        h.check(f"{how}: one that is disturbed is not", done.get("ok") and done.get("status") == "partial" and "was to stand still" in str(done.get("warnings")), done)
        h.expect(f"{how}: and the archive says so", manifest(h, done["archive_name"])["consistency"], "live")
        h.expect(f"{how}: the container still runs", h.state("app"), "true false")
    h.docker("run", "-d", "--name", "loop", "--restart", "always", "-v", "loop:/data", "alpine:3.19", "sh", "-c", "echo x >> /data/log; exit 1")
    wait("a container that waits for its next start", lambda: h.docker("inspect", "-f", "{{.State.Status}} {{.RestartCount}}", "loop").split()[0] == "restarting" and int(h.docker("inspect", "-f", "{{.RestartCount}}", "loop")) > 6, 60)
    r = h.back_up("loop")
    h.check("one that keeps restarting is stopped for its backup", r.get("ok") and r.get("status") == "complete" and manifest(h, r["archive_name"])["consistency"] == "stopped", r)
    wait("it to go on", lambda: h.docker("inspect", "-f", "{{.State.Status}}", "loop") in ("restarting", "running"), 30)
    h.helpers_gone()


LONE = """
import sqlite3, time
c = sqlite3.connect('/data/app.db', isolation_level=None)
c.execute('pragma journal_mode=MODE'); c.execute('create table if not exists t(v)')
while True: c.execute('insert into t values (1)'); time.sleep(0.05)
"""


def case_lone_file(h):
    """An SQLite database that is mounted as a single file, so its WAL is outside of the mount."""
    h.ddd()
    for mode in ("wal", "delete"):
        h.on(f"mkdir -p /srv/{mode}; touch /srv/{mode}/app.db")
        h.docker("run", "-d", "--init", "--name", mode, "-v", f"/srv/{mode}/app.db:/data/app.db", "python:3.12-alpine", "python", "-c", LONE.replace("MODE", mode))
    wait("the WAL", lambda: int(h.inside("wal", "stat -c %s /data/app.db-wal")) > 0)
    r = h.back_up("wal")
    h.check("with a WAL the backup is not complete, and says what to do", r.get("ok") and r.get("status") == "partial" and "Mount the folder /data" in str(r.get("warnings")), r)
    h.expect("the archive says so", manifest(h, r["archive_name"])["files_missed"], 1)
    r = h.back_up("delete")
    h.check("with a journal it is", r.get("ok") and r.get("status") == "complete" and not r.get("warnings"), r)
    h.docker("stop", "-t", "1", "wal")
    r = h.back_up("wal")
    h.check("a WAL that a killed app left behind is missed too", r.get("status") == "partial", r)
    h.helpers_gone()


def case_deep(h):
    """Folders that nobody can open by their path are missing, not deleted."""
    h.ddd()
    h.app("deep", "deep")
    h.inside("deep", "cd /data; echo top > top; n=$(printf %0200d 0); for i in $(seq 22); do mkdir $n; cd ./$n; done; echo x > f")
    r = h.back_up("deep")
    h.check("the backup is not complete", r.get("ok") and r.get("status") == "partial" and "cannot be read" in str(r.get("warnings")), r)
    h.helpers_gone()


def case_one_login(h):
    """DDD only knows a login for one of several databases. The files have to bring back the others."""
    h.ddd()
    h.docker("run", "-d", "--name", "pg", "-v", "pg:/var/lib/postgresql/data", "-e", "POSTGRES_USER=app", "-e", "POSTGRES_PASSWORD=x", "postgres:15-alpine")
    psql = lambda db, q, user="app": h.docker("exec", "pg", "psql", "-h", "127.0.0.1", "-U", user, "-d", db, "-Atc", q, check=False)
    wait("postgres", lambda: psql("app", "select 1") == "1")
    psql("app", "create table t(v text); insert into t values ('mine')")
    psql("app", "create role boss superuser login password 'y'")
    psql("app", "create database other", "boss")
    psql("other", "create table t(v text); insert into t values ('theirs')", "boss")
    psql("app", "alter role app nosuperuser", "boss")
    h.docker("run", "-d", "--name", "my", "-v", "my:/var/lib/mysql", "-e", "MYSQL_RANDOM_ROOT_PASSWORD=yes", "-e", "MYSQL_DATABASE=crm", "-e", "MYSQL_USER=me", "-e", "MYSQL_PASSWORD=pw", "mysql:8.4")
    root = ""

    def sql(q, user="me", pw="pw"):
        return h.docker("exec", "-i", "-e", f"MYSQL_PWD={pw}", "my", "mysql", f"-u{user}", "-h127.0.0.1", "-N", inp=q.encode(), check=False)
    wait("mysql", lambda: sql("select 1") == "1", 180)
    root = next(line.split("PASSWORD:")[1].strip() for line in sh("docker", "exec", h.name, "sh", "-c", "docker logs my 2>&1").splitlines() if "GENERATED ROOT PASSWORD" in line)
    sql("create database other; create table other.t(v text); insert into other.t values ('theirs'); set global log_bin_trust_function_creators = 1", "root", root)
    sql("use crm; create table t(v text); insert into t values ('mine'); create procedure hello() select 'hi'; create event tidy on schedule every 1 day do delete from t where v = ''")
    for name, look in (("pg", lambda: (psql("app", "select v from t"), psql("other", "select v from t", "boss"))),
                       ("my", lambda: (sql("select v from crm.t"), sql("select v from other.t", "root", root)))):
        h.expect(f"{name}: both databases are filled", look(), ("mine", "theirs"))
        r = h.back_up(name)
        h.check(f"{name}: the server was stopped for its files", r.get("ok") and r.get("status") == "complete" and "while it was stopped; also a dump of one database" in r.get("db_method", ""), r)
        h.check(f"{name}: a warning says what the dump has", "only the one database" in str(r.get("warnings")) and "without its" not in str(r.get("warnings")), r.get("warnings"))
        wait(name, lambda: look()[0] == "mine", 60)
        x = h.restore(r["archive_name"])
        h.check(f"{name}: a restore uses the files", x.get("ok") and not x.get("db_imported"), x)
        wait(name, lambda: look()[0] == "mine", 120)
        h.expect(f"{name}: and brings both databases", look(), ("mine", "theirs"))
    h.expect("the dump has routines and events", h.docker("run", "--rm", "-v", "ddd_backups:/b:ro", "alpine:3.19", "sh", "-c", f"tar -xzOf /b/{r['archive_name']} db_dumps/all_databases.sql | grep -cE 'PROCEDURE `hello`|EVENT `tidy`' >/dev/null && echo yes"), "yes")
    h.helpers_gone()


def case_postgres_tls(h):
    """Certificates and settings in the data folder come along with a dump."""
    h.ddd()
    data = "/var/lib/postgresql/data"
    h.docker("run", "-d", "--name", "pg", "-v", f"pg:{data}", "-e", "POSTGRES_PASSWORD=x", "postgres:16-alpine")
    sql = lambda q: h.docker("exec", "-e", "PGSSLMODE=require", "pg", "psql", "-h", "127.0.0.1", "-U", "postgres", "-Atc", q, check=False)
    wait("postgres", lambda: h.docker("exec", "pg", "psql", "-h", "127.0.0.1", "-U", "postgres", "-Atc", "select 1") == "1")
    h.on("apk add -q openssl; cd /srv; openssl req -x509 -newkey rsa:2048 -nodes -keyout server.key -out server.crt -days 30 -subj /CN=pg 2>/dev/null")
    for f in ("server.key", "server.crt"):
        h.docker("cp", f"/srv/{f}", f"pg:{data}/{f}")
    h.docker("exec", "pg", "sh", "-c", f"cd {data}; chown postgres:postgres server.*; chmod 600 server.key; mkdir conf.d; echo 'work_mem = 7MB' > conf.d/mine.conf; chown -R postgres:postgres conf.d; printf \"ssl = on\\ninclude_dir 'conf.d'\\n\" >> postgresql.conf")
    h.docker("restart", "pg")
    wait("postgres with TLS", lambda: sql("show ssl") == "on")
    sql("create table t(v text); insert into t values ('one')")
    full = h.back_up("pg")
    h.check("a full backup", full.get("status") == "complete" and full.get("db_method", "").endswith("dump and files"), full)
    sql("insert into t values ('two')")
    small = h.back_up("pg", style="changes")
    h.check("a small one has the database as a dump", small.get("status") == "complete" and small.get("db_method", "").endswith(": dump"), small)
    for name, r, want in (("the small one", small, "one,two"), ("the full one, by its dump", full, "one")):
        x = h.restore(r["archive_name"], db_source="dump")
        h.check(f"{name} is restored", x.get("ok") and x.get("db_imported"), x)
        wait("postgres", lambda: sql("select 1") == "1", 60)
        h.expect(f"{name}: rows, over TLS, with the settings", (sql("select string_agg(v, ',') from t"), sql("show ssl"), sql("show work_mem")), (want, "on", "7MB"))
        h.expect(f"{name}: the key is still closed", h.docker("exec", "pg", "stat", "-c", "%a %U", f"{data}/server.key"), "600 postgres")
    h.helpers_gone()


def case_standalone_mongo(h):
    """A dump of a MongoDB without a replica set is not of one moment, so its files are."""
    h.ddd()
    h.docker("run", "-d", "--name", "mongo", "-v", "mongo:/data/db", "mongo:7")
    js = lambda q: h.docker("exec", "mongo", "mongosh", "--quiet", "--eval", q, "shop", check=False)
    wait("mongo", lambda: js("db.runCommand({ping:1}).ok") == "1")
    js("db.o.insertMany([...Array(500).keys()].map(i=>({_id:i})))")
    r = h.back_up("mongo")
    h.check("it was stopped and has a dump as well", r.get("status") == "complete" and "while it was stopped; also a dump" in r.get("db_method", "") and r.get("db_dump_bytes", 0) > 0 and not r.get("warnings"), r)
    live = h.back_up("mongo", quiesce="live")
    h.check("never interrupted, it warns", "may not be from the same moment" in str(live.get("warnings")), live)
    for source, by_dump in (("auto", False), ("dump", True)):
        js("db.o.drop()")
        x = h.restore(r["archive_name"], db_source=source)
        h.check(f"restore ({source})", x.get("ok") and bool(x.get("db_imported")) == by_dump, x)
        wait("mongo", lambda: js("db.runCommand({ping:1}).ok") == "1")
        h.expect(f"restore ({source}): the rows", js("db.o.countDocuments()"), "500")
    h.helpers_gone()


def case_locked_tables(h):
    """Tables that keep no snapshots are locked for the dump, so that they fit together."""
    h.ddd()
    h.docker("run", "-d", "--name", "db", "-v", "data:/var/lib/mysql", "-e", "MARIADB_ROOT_PASSWORD=x", "mariadb:11")
    sql = lambda q: h.docker("exec", "-i", "-e", "MYSQL_PWD=x", "db", "mariadb", "-uroot", "-h127.0.0.1", "-N", inp=q.encode(), check=False)
    wait("the database", lambda: sql("select 1") == "1", 180)
    sql("create database shop; use shop; create table a(id int primary key auto_increment) engine=MyISAM; create table b(id int primary key auto_increment, x longtext) engine=InnoDB; create table z(id int primary key auto_increment) engine=Aria;"
        + "insert into b(x) values " + ",".join(["(repeat('x', 1000000))"] * 60) + ";")
    h.docker("exec", "-d", "-e", "MYSQL_PWD=x", "db", "sh", "-c", "while :; do echo 'insert into shop.a values (); insert into shop.z values ();'; done | mariadb -uroot")
    wait("rows", lambda: int(sql("select count(*) from shop.z")) > 100)
    started = h.docker("inspect", "-f", "{{.State.StartedAt}}", "db")
    r = h.back_up("db")
    h.check("a dump, without a stop", r.get("status") == "complete" and r.get("db_method", "").endswith("dump and files") and h.docker("inspect", "-f", "{{.State.StartedAt}}", "db") == started, r)
    x = h.restore(r["archive_name"], db_source="dump")
    h.check("restore", x.get("ok") and x.get("db_imported"), x)
    wait("the database", lambda: sql("select 1") == "1", 180)
    a, z = (int(sql(f"select count(*) from shop.{t}")) for t in "az")
    h.check("both tables are of the same moment", a >= 100 and a - z in (0, 1), (a, z))
    h.helpers_gone()


def job(h, r, secs=90):
    """The end of a job that runs in the background."""
    now = lambda: h.api("GET", f"/api/jobs/{r['job_id']}")["job"]
    wait("the job", lambda: now()["status"] not in ("queued", "running"), secs)
    return now()


def case_marker(h):
    """With DDD_REQUIRE_MOUNT_MARKER, a new container takes no folder on trust. It marks those that it can tell itself."""
    strict = ["-e", "DDD_REQUIRE_MOUNT_MARKER=1"]
    marked = lambda path: h.on(f"test -f {path}/.ddd-mount-ok && echo yes || echo no")
    cli = lambda *words: h.docker("exec", "ddd", "/ddd", *words, check=False)
    h.app("note", "note")

    # The folder below a drive that is not mounted
    h.on("mkdir -p /srv/nas")
    h.start("-v", "ddd_data:/data", "-v", "/srv/nas:/backups", *strict)
    r = h.back_up("note")
    h.check("without the drive there is no backup", not r.get("ok") and "not mounted" in r.get("error", ""), r)
    h.expect("and nothing is written there", h.on("ls -A /srv/nas"), "")
    h.expect("a volume of Docker is marked without help", h.docker("run", "--rm", "-v", "ddd_data:/d", "alpine:3.19", "ls", "/d/.ddd-mount-ok"), "/d/.ddd-mount-ok")
    h.docker("rm", "-fv", "ddd")

    # The same with the drive: its top folder is there, so DDD marks it.
    h.on("dd if=/dev/zero of=/srv/disk bs=1M count=64 2>/dev/null; mkfs.vfat /srv/disk; mount -t vfat -o loop /srv/disk /srv/nas")
    h.start("-v", "ddd_data:/data", "-v", "/srv/nas:/backups", *strict)
    r = h.back_up("note")
    h.check("with the drive there is one", r.get("ok") and marked("/srv/nas") == "yes", r)
    h.docker("rm", "-fv", "ddd")
    h.on("umount /srv/nas")
    h.start("-v", "ddd_data:/data", "-v", "/srv/nas:/backups", *strict)
    r = h.back_up("note")
    h.check("a new container without it notices", not r.get("ok") and h.on("ls -A /srv/nas") == "", r)

    # Everything in one folder that only the user can vouch for. DDD goes on as soon as somebody does.
    h.on("mkdir -p /srv/all")
    h.start("-v", "/srv/all:/backups", *strict)
    h.check("a folder that can be the wrong one waits", not h.back_up("note").get("ok") and h.on("ls -A /srv/all") == "")
    h.on("touch /srv/all/.ddd-mount-ok")
    h.api("GET", "/api/containers")  # which loads the jobs
    said = json.loads(cli("schedule", "add", "--name", "Late", "--cron", "0 3 1 1 *", "--all", "--json"))
    names = lambda: [s["name"] for s in h.api("GET", "/api/schedules")["schedules"]]
    h.expect("a job that is added right after that is known", names(), ["Late"])
    ran = cli("schedule", "run", said.get("id", "") or said.get("schedule", {}).get("id", ""))
    h.check("and runs without a restart", "not found" not in ran and h.api("GET", "/api/backups")["archives"], ran)
    h.helpers_gone()


def case_split(h):
    """/data, /staging, /backups and /offsite, each on a disk of its own, and what happens when one of them goes away."""
    offsite = lambda: h.api("GET", "/api/offsite")["offsite"]
    h.on("mount --make-rshared /; for d in ssd nas usb; do mkdir -p /mnt/$d; mount -t tmpfs -o size=300m tmpfs /mnt/$d; done; mkdir /mnt/usb/ddd")
    mounts = ["-v", "ddd_data:/data", "-v", "/mnt/ssd:/staging", "-v", "/mnt/nas:/backups"]
    all_four = [*mounts, "-v", "/mnt/usb/ddd:/offsite"]
    h.start(*all_four)
    s = h.api("GET", "/api/status")
    h.expect("each folder is found", [s.get(f"{n}_dir") for n in ("data", "staging", "backup", "offsite")], ["/data", "/staging", "/backups", "/offsite"])
    h.expect("and where it comes from", [s.get(f"{n}_mount_source") for n in ("data", "staging", "backup", "offsite")], ["ddd_data", "/mnt/ssd", "/mnt/nas", "/mnt/usb/ddd"])
    h.check("each is there, and each disk counts once", all(s.get(f"{n}_ok") for n in ("data", "staging", "backup", "offsite")) and len(s["disks"]) == 4 and s["split"], s)
    h.app("notes", "notes")
    h.inside("notes", "echo one > /data/f; head -c 6000000 /dev/urandom > /data/g")
    a = h.back_up("notes")
    h.check("a full backup", a.get("ok") and h.look(a["archive_name"]).get("ok"), a)
    h.inside("notes", "echo two > /data/f")
    b = h.back_up("notes", style="changes")
    h.check("a small one builds on it", b.get("ok") and b.get("base") == a["archive_name"] and h.look(b["archive_name"]).get("ok"), b)
    st = h.api("POST", "/api/backup/stack?sync=1", {"stack": "one", "containers": ["notes"]})
    h.check("a stack", st.get("ok") and h.look(st["archive_name"]).get("ok"), st)
    names = {a["archive_name"], b["archive_name"], st["archive_name"]}
    h.check("both are in the list", {x["filename"] for x in h.api("GET", "/api/backups")["archives"]} == names, h.api("GET", "/api/backups"))
    h.expect("the backup folder holds nothing else", set(h.on("ls -A /mnt/nas").split()) - {"README.txt", ".ddd-mount-ok", "ddd-config.json"}, names)
    h.expect("and nothing is left in staging", h.on("find /mnt/ssd -type f ! -name .ddd-mount-ok"), "")
    r = h.api("GET", f"/api/backups/{b['archive_name']}/files?folder=data/volumes/data")
    h.check("browse", {"f", "g"} <= {i["name"] for i in r.get("items", [])}, r)
    x = h.api("POST", "/api/restore/files?wait=true", {"archive_filename": a["archive_name"], "paths": ["data/volumes/data/f"], "overwrite": True})
    h.check("a single file goes back", h.inside("notes", "cat /data/f") == "one", x)
    r = h.restore(b["archive_name"])
    h.check("the small one is restored", r.get("ok") and h.inside("notes", "cat /data/f; wc -c < /data/g").split() == ["two", "6000000"], r)
    r = h.back_up("ddd")
    h.check("DDD's own folders are in no backup", not h.on("docker run --rm -v /mnt/nas:/b alpine:3.19 sh -c 'for f in /b/ddd_*.tar.gz; do [ -e $f ] && tar tzf $f; done' | grep '^data/.*tar.gz' || true"), r)
    j = h.api("POST", "/api/schedules", {"id": "", "name": "Nightly", "target_kind": "all", "schedule": "0 3 * * *", "keep_last": 3})
    h.check("a job is saved", j.get("ok"), j)
    wait("the settings beside the backups", lambda: "Nightly" in h.on("cat /mnt/nas/ddd-config.json"), 20)
    h.check("a copy of the settings is with the backups", True)

    wait("the copies", lambda: not offsite().get("waiting"), 60)
    o = offsite()
    h.check("every backup is on the other drive", o.get("kind") == "folder" and names <= set(h.on("ls /mnt/usb/ddd").split()), (o, h.on("ls -la /mnt/usb/ddd")))
    h.expect("and they are the same", h.on("cd /mnt/nas; for f in notes_*; do cmp $f /mnt/usb/ddd/$f || echo $f; done"), "")
    for n in (b["archive_name"], a["archive_name"]):
        h.api("DELETE", f"/api/backups/{n}")
    h.expect("both are gone here", h.on("ls /mnt/nas | grep -c '^notes_' || true"), "0")
    r = job(h, h.api("POST", "/api/offsite/fetch", {"archive_filename": b["archive_name"]}))
    h.check("the small one comes back with the full one", r.get("status") == "done" and {a["archive_name"], b["archive_name"]} <= set(h.on("ls /mnt/nas").split()), r)
    h.inside("notes", "echo three > /data/f")
    r = h.restore(b["archive_name"])
    h.check("and is restored", r.get("ok") and h.inside("notes", "cat /data/f") == "two", r)

    # Killed in the middle, with files in both places
    h.docker("kill", "ddd")
    h.on("mkdir -p /mnt/ssd/.staging_x; echo x > /mnt/ssd/.staging_x/dump; echo half > /mnt/nas/web_1700000000.tar.gz.tmp")
    h.docker("start", "ddd")
    h.up()
    h.expect("a start clears what was cut off", h.on("find /mnt/ssd /mnt/nas -name '*.tmp' -o -name dump"), "")

    # The drive with the backups is not there at the start
    h.docker("stop", "ddd")
    h.on("mkdir -p /mnt/.keep; mount --bind /mnt/nas /mnt/.keep; umount /mnt/nas")
    h.docker("start", "ddd")
    h.up()
    s = h.api("GET", "/api/status")
    h.check("without the backups the page is there and says so", s["data_ok"] and not s["backup_ok"] and s["backups_ok"] is False, s)
    r = h.back_up("notes")
    h.check("no backup is made", not r.get("ok") and "not mounted" in r.get("error", ""), r)
    r = h.api("POST", "/api/schedules", {"id": "", "name": "Weekly", "target_kind": "all", "schedule": "7d", "keep_last": 3})
    h.check("jobs can still be changed", r.get("ok") and {x["name"] for x in h.api("GET", "/api/schedules")["schedules"]} == {"Nightly", "Weekly"}, r)
    h.expect("nothing is on the computer's own disk", h.on("find /mnt/nas -type f"), "")
    h.docker("stop", "ddd")
    h.on("mount --bind /mnt/.keep /mnt/nas")
    h.docker("start", "ddd")
    h.up()
    r = h.back_up("notes")
    h.check("with the drive it goes on", r.get("ok") and h.api("GET", "/api/status")["backup_ok"], r)

    # The other drive comes and goes while DDD runs. The folder above it is mounted, so that DDD sees that.
    h.start(*mounts, "-v", "/mnt:/mnt:rslave", "-e", "DDD_OFFSITE_DIR=/mnt/usb/ddd")
    wait("the copies", lambda: not offsite().get("waiting"), 60)
    h.check("the same drive under another path is used", offsite().get("kind") == "folder", offsite())
    h.on("mkdir -p /srv/usb; mount --bind /mnt/usb /srv/usb; umount /mnt/usb")
    late = h.back_up("notes")
    h.check("a backup while it is away", late.get("ok"), late)
    h.api("POST", "/api/offsite/check")
    wait("a word about it", lambda: "not mounted" in json.dumps(offsite()), 60)
    h.expect("nothing is written in its place", h.on("find /mnt/usb -type f"), "")
    h.on("mount --bind /srv/usb /mnt/usb")
    wait("the copy, without a word from anyone", lambda: late["archive_name"] in h.on("ls /mnt/usb/ddd").split(), 150)
    h.check("copying goes on by itself when it is back", True)

    h.start(*mounts, "-v", "/mnt/nas:/offsite")
    r = offsite()
    h.check("the backup folder is no second drive", r.get("problem") and "/offsite" in json.dumps(r), r)
    h.helpers_gone()


def case_upgrade(h):
    """From one folder for everything to several."""
    h.ddd()
    h.app("notes", "notes")
    h.inside("notes", "echo one > /data/f")
    a = h.back_up("notes")
    j = h.api("POST", "/api/schedules", {"id": "", "name": "Nightly", "target_kind": "all", "schedule": "0 3 * * *", "keep_last": 3})
    h.check("a backup and a job, all in /backups", a.get("ok") and j.get("ok"), (a, j))
    s = h.api("GET", "/api/status")
    h.expect("one folder for everything", {s["data_dir"], s["staging_dir"], s["backup_dir"]}, {"/backups"})
    vol = lambda v, script: h.docker("run", "--rm", "-v", f"{v}:/v", "alpine:3.19", "sh", "-c", script)
    h.check("and nothing new in it", "/v/.ddd/" in vol("ddd_backups", "find /v -path '*schedules*'") and not vol("ddd_backups", "ls -A /v | grep -E 'staging|ddd-config|migrated' || true"))
    jobs = lambda: [x["name"] for x in h.api("GET", "/api/schedules")["schedules"]]
    archives = lambda: {x["filename"] for x in h.api("GET", "/api/backups?refresh=1")["archives"]}

    h.start("-v", "ddd_data:/data", "-v", "ddd_backups:/backups")
    h.expect("with /data, the job is still there", jobs(), ["Nightly"])
    h.expect("and the backup", archives(), {a["archive_name"]})
    h.check("the old settings are kept aside", vol("ddd_backups", "ls -A /v | grep ddd") .split().count(".ddd.migrated") == 1 and ".ddd" not in vol("ddd_backups", "ls -A /v").split(), vol("ddd_backups", "ls -A /v"))
    h.start("-v", "ddd_data:/data", "-v", "ddd_backups:/backups")
    h.expect("a second start changes nothing", (jobs(), archives()), (["Nightly"], {a["archive_name"]}))

    # The same volume in the new place
    vol("ddd_backups", "mv /v/.ddd.migrated /v/.ddd")
    h.start("-v", "ddd_backups:/data")
    h.expect("the old volume at /data has everything", (jobs(), archives()), (["Nightly"], {a["archive_name"]}))
    h.expect("the backup has moved", vol("ddd_backups", "ls /v/backups | grep notes"), a["archive_name"])
    b = h.back_up("notes")
    h.check("and it works", b.get("ok") and h.look(b["archive_name"]).get("ok") and h.restore(a["archive_name"]).get("ok"), b)

    # Another disk for the backups. The older ones stay until somebody asks.
    h.on("mkdir -p /srv/nas; mount -t tmpfs -o size=200m tmpfs /srv/nas")
    h.start("-v", "ddd_backups:/data", "-v", "/srv/nas:/backups")
    s = h.api("GET", "/api/status")
    h.check("backups on the old disk are counted, not moved", s["leftovers"]["count"] == 2 and s["leftovers"]["bytes"] > 0 and archives() == set(), s["leftovers"])
    r = job(h, h.api("POST", "/api/storage/move-leftovers"))
    h.check("they move when asked", archives() == {a["archive_name"], b["archive_name"]} and h.api("GET", "/api/status")["leftovers"]["count"] == 0, r)
    h.expect("none is there twice", vol("ddd_backups", "ls /v/backups | grep -c notes || true"), "0")
    h.check("and they are whole", all(h.look(n).get("ok") for n in (a["archive_name"], b["archive_name"])))
    h.expect("the job is still there", jobs(), ["Nightly"])
    h.helpers_gone()


CASES = {
    "disk": (case_disk, []),
    "target_disk": (case_target_disk, []),
    "drive": (case_drive, []),
    "key": (case_key, []),
    "mysql80": (database_case("mysql:8.0", "mysql", "MYSQL"), ["mysql:8.0"]),
    "mysql84": (database_case("mysql:8.4", "mysql", "MYSQL"), ["mysql:8.4"]),
    "mariadb11": (database_case("mariadb:11", "mariadb", "MARIADB"), ["mariadb:11"]),
    "arm64": (case_arm64, ["postgres:15-alpine"]),
    "held": (case_held, []),
    "lone_file": (case_lone_file, ["python:3.12-alpine"]),
    "deep": (case_deep, []),
    "one_login": (case_one_login, ["postgres:15-alpine", "mysql:8.4"]),
    "postgres_tls": (case_postgres_tls, ["postgres:16-alpine"]),
    "standalone_mongo": (case_standalone_mongo, ["mongo:7"]),
    "locked_tables": (case_locked_tables, ["mariadb:11"]),
    "split": (case_split, []),
    "marker": (case_marker, []),
    "upgrade": (case_upgrade, []),
}


def run(name, port):
    case, images = CASES[name]
    h, t0 = None, time.time()
    try:
        h = Host(name, port, [ARM_IMAGE if name == "arm64" else IMAGE, "alpine:3.19", *images])
        case(h)
    except Exception as e:
        RESULTS.append((f"{name} ran to the end", False))
        with PRINTING:
            print(f"  FAIL  {name} ran to the end   <- {str(e)[:1200]}", flush=True)
    finally:
        with PRINTING:
            print(f"== {name}   [{time.time() - t0:.0f} s]", *(h.out if h else []), sep="\n", flush=True)
        if not os.environ.get("DDD_KEEP"):
            sh("docker", "rm", "-fv", f"ddd-edge-{name}", check=False)


def main():
    todo = sys.argv[1:] or list(CASES)
    # Not more than four at once: three of them run a big database server.
    jobs = max(1, int(os.environ.get("DDD_EDGE_JOBS", "4")))
    with ThreadPoolExecutor(jobs) as pool:
        for n in todo:
            pool.submit(run, n, 18110 + list(CASES).index(n))
    bad = [n for n, ok in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(bad)} of {len(RESULTS)} edge checks passed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
