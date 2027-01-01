#!/usr/bin/env python3
"""Blood Chaos Suite: concurrency storms, SIGKILL crash recovery, hostile filesystems, and bit-flip fuzzing.

Runs inside an isolated throwaway Docker-in-Docker host (`ddd-chaos`) so real host containers are untouched.

    docker build -t ddd:drill -f blood/Dockerfile blood
    python blood/drill/chaos_checks.py
"""
import hashlib
import json
import os
import random
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

HOST = "ddd-chaos"
PORT = 18093
IMAGE = os.environ.get("DDD_IMAGE", "ddd:drill")
RESULTS = []


def sh(*cmd, inp=None, check=True):
    p = subprocess.run(cmd, input=inp, capture_output=True)
    if check and p.returncode:
        raise RuntimeError(f"{' '.join(cmd)[:240]}\n{p.stdout.decode(errors='replace')}{p.stderr.decode(errors='replace')}")
    return p.stdout.decode(errors="replace").strip()


def dind(*args, inp=None, check=True):
    return sh("docker", "exec", "-i", HOST, "docker", *args, inp=inp, check=check)


# The scripts below stop a worker (`pkill -STOP`) before they kill it: on a busy computer `docker kill` alone takes so
# long that the worker is done first.
# Docker lists a new worker a moment after it began to work. Without a name nothing is killed, and it stays stopped.
WORKER_IDS = """#!/bin/sh
for i in $(seq 200); do docker ps -q -f name=ddd-worker-rs- | grep . && exit 0; sleep 0.05; done
exit 1
"""


def on_host(*args, inp=None, check=True):
    return sh("docker", "exec", "-i", HOST, *args, inp=inp, check=check)


def api(method, path, body=None, raw=None, timeout=120):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", data=data, method=method)
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            status, out = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, out = e.code, e.read()
    try:
        return status, json.loads(out)
    except ValueError:
        return status, out


def wait(what, fn, secs=60):
    end = time.time() + secs
    while time.time() < end:
        try:
            if fn():
                return
        except Exception:
            pass
        time.sleep(0.25)
    raise RuntimeError(f"timed out waiting for {what}")


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(("  ok    " if ok else "  FAIL  ") + name + ("" if ok else f"   <- {str(detail)[:400]}"), flush=True)


def load_image(img):
    if img != IMAGE and not sh("docker", "images", "-q", img):
        sh("docker", "pull", "-q", img)
    save = subprocess.Popen(["docker", "save", img], stdout=subprocess.PIPE)
    subprocess.run(["docker", "exec", "-i", HOST, "docker", "load"], stdin=save.stdout, check=True, capture_output=True)
    save.wait()


def start_ddd(extra_env=None, more=()):
    dind("rm", "-fv", "ddd", check=False)
    args = ["run", "-d", "--name", "ddd", "-p", "8080:8080",
            "-v", "/var/run/docker.sock:/var/run/docker.sock",
            "-v", "ddd_backups:/backups", "-e", "DDD_AUTH=off"]
    for k, v in (extra_env or {}).items():
        args += ["-e", f"{k}={v}"]
    args += [*more, IMAGE]
    dind(*args)
    wait("ddd healthy", lambda: api("GET", "/api/health")[1].get("ok"))


def wait_job(jid, secs=90):
    wait(f"job {jid}", lambda: api("GET", f"/api/jobs/{jid}")[1].get("job", {}).get("status") in ("done", "failed", "cancelled"), secs)
    return api("GET", f"/api/jobs/{jid}")[1].get("job", {})


def list_backup_files():
    out = dind("run", "--rm", "-v", "ddd_backups:/b:ro", "alpine:3.19", "sh", "-c", "ls -1A /b")
    return [x for x in out.splitlines() if x]


def read_meta_file(rel):
    return dind("run", "--rm", "-v", "ddd_backups:/b:ro", "alpine:3.19", "sh", "-c", f"cat /b/.ddd/{rel} 2>/dev/null || true")


def chaos_parallel_storm():
    print("\n== Chaos 1: Parallel Storm ==", flush=True)
    for i in range(1, 5):
        dind("run", "-d", "--name", f"storm-{i}", "-v", f"storm_v{i}:/data", "alpine:3.19", "sleep", "infinity")
        dind("exec", f"storm-{i}", "sh", "-c", f"dd if=/dev/urandom of=/data/blob.bin bs=1M count=2 2>/dev/null && echo storm-{i} > /data/id.txt")

    # Seed one archive so download/inspect can fire during the storm
    st, j0 = api("POST", "/api/backup/container", {"container": "storm-1", "scope": "full"})
    j0_done = wait_job(j0["job_id"])
    seed_arc = j0_done["archive_name"]

    st, sch = api("POST", "/api/schedules", {"id": "", "name": "StormJob", "target_kind": "list", "targets": ["container:storm-2", "container:storm-3"], "schedule": "24h", "keep_last": 5})
    check("storm schedule created", st == 200 and sch.get("ok"), (st, sch))
    sch_id = sch.get("schedule", {}).get("id") or sch.get("id")

    errors = []
    job_ids = []
    lock = threading.Lock()

    def fire_backup(cname, cancel=False):
        try:
            code, r = api("POST", "/api/backup/container", {"container": cname, "scope": "full"})
            if code >= 500 or not r.get("job_id"):
                with lock:
                    errors.append(f"backup {cname}: {code} {r}")
                return
            with lock:
                job_ids.append(r["job_id"])
            if cancel:
                time.sleep(0.15)
                api("POST", f"/api/jobs/{r['job_id']}/cancel")
        except Exception as e:
            with lock:
                errors.append(f"backup {cname} exc: {e}")

    def fire_schedule():
        try:
            code, r = api("POST", f"/api/schedules/{sch_id}/run")
            if code >= 500 or not r.get("job_id"):
                with lock:
                    errors.append(f"schedule: {code} {r}")
            else:
                with lock:
                    job_ids.append(r["job_id"])
        except Exception as e:
            with lock:
                errors.append(f"schedule exc: {e}")

    def fire_reads():
        try:
            for _ in range(4):
                c1, _ = api("GET", f"/api/backups/{urllib.parse.quote(seed_arc)}/inspect")
                c2, _ = api("GET", f"/api/backups/{urllib.parse.quote(seed_arc)}/download")
                c3, _ = api("GET", "/api/containers")
                if any(c >= 500 for c in (c1, c2, c3)):
                    with lock:
                        errors.append(f"read 5xx: {c1} {c2} {c3}")
        except Exception as e:
            with lock:
                errors.append(f"read exc: {e}")

    threads = [
        threading.Thread(target=fire_backup, args=("storm-1", False)),
        threading.Thread(target=fire_backup, args=("storm-2", False)),
        threading.Thread(target=fire_backup, args=("storm-3", False)),
        threading.Thread(target=fire_backup, args=("storm-4", True)),
        threading.Thread(target=fire_schedule),
        threading.Thread(target=fire_reads),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    for jid in job_ids:
        wait_job(jid, secs=120)

    check("zero 5xx or thread errors during parallel storm", not errors, errors)
    check("ddd still healthy after storm", api("GET", "/api/health")[1].get("ok"))

    # The same container several times at once: every backup keeps its own archive
    twins = [api("POST", "/api/backup/container", {"container": "storm-1", "scope": "full"})[1].get("job_id") for _ in range(4)]
    done = [wait_job(t, secs=120) for t in twins]
    names = [d.get("archive_name") for d in done]
    check("simultaneous backups of one container all succeed", all(d.get("status") == "done" for d in done), done)
    check("simultaneous backups of one container have different names", len(set(names)) == len(names), names)
    scans = [api("GET", f"/api/backups/{urllib.parse.quote(n or 'none')}/inspect")[1] for n in names]
    check("each of them is whole", all(s.get("scan", {}).get("ok") for s in scans), scans)

    # Verify JSONL integrity (zero torn/corrupt lines)
    for fname in ("history.jsonl", "audit.jsonl"):
        raw = read_meta_file(fname)
        lines = [l for l in raw.splitlines() if l.strip()]
        bad_lines = []
        for idx, line in enumerate(lines):
            try:
                json.loads(line)
            except ValueError as e:
                bad_lines.append((idx, str(e), line[:80]))
        check(f"{fname} has {len(lines)} valid JSONL lines (no torn writes)", len(lines) > 0 and not bad_lines, bad_lines)

    workers = [c for c in dind("ps", "-a", "--format", "{{.Names}}").splitlines() if c.startswith("ddd-worker-")]
    check("zero orphaned ddd-worker containers after storm", not workers, workers)
    tmps = [f for f in list_backup_files() if ".tmp" in f]
    check("zero leftover .tmp files in /backups after storm", not tmps, tmps)
    paused = dind("ps", "-q", "-f", "status=paused")
    check("zero containers left paused after storm", not paused, paused)


def kill_ddd_during_pause(how="docker kill -s KILL ddd >/dev/null; docker inspect -f 'paused={{.State.Paused}}' pause-victim"):
    """Returns `paused=true` if pause-victim was paused when ddd died."""
    return on_host("sh", "-c", """
n=0
while [ $n -lt 400 ]; do
  if [ "$(docker inspect -f '{{.State.Paused}}' pause-victim)" = true ]; then
    HOW
    exit 0
  fi
  n=$((n+1)); sleep 0.02
done
echo never-paused
""".replace("HOW", how), check=False)


def chaos_sigkill_and_aborted_tcp():
    print("\n== Chaos 2: Mid-Flight SIGKILL & Aborted TCP ==", flush=True)
    # 2a. Abruptly dropped TCP upload leaves zero partial files and releases transfer slot
    s = socket.create_connection(("127.0.0.1", PORT), timeout=5)
    s.sendall(
        b"POST /api/backups/upload?filename=aborted_1750000001.tar.gz HTTP/1.1\r\n"
        b"Host: localhost\r\n"
        b"Content-Length: 25000000\r\n\r\n" + b"X" * 131072
    )
    time.sleep(0.2)
    s.close()
    time.sleep(0.8)
    leftover = [f for f in list_backup_files() if "aborted_1750000001" in f or ".tmp" in f]
    check("aborted TCP upload left no partial archive or .tmp", not leftover, leftover)
    check("ddd still healthy after aborted upload", api("GET", "/api/health")[1].get("ok"))

    # 2b. SIGKILL ddd mid-backup while a container is paused. The loop runs inside the host, right next to Docker, so the
    # kill lands while the container is paused; if it does not, the check below fails instead of testing nothing.
    dind("run", "-d", "--name", "pause-victim", "-v", "pause_vol:/data", "alpine:3.19", "sleep", "infinity")
    dind("exec", "pause-victim", "sh", "-c", "dd if=/dev/urandom of=/data/big.bin bs=1M count=400 2>/dev/null")
    st, j = api("POST", "/api/backup/container", {"container": "pause-victim", "scope": "full", "quiesce": "pause"})
    check("pause-victim backup started", st in (200, 202) and bool(j.get("job_id")), (st, j))
    seen = kill_ddd_during_pause()
    check("ddd was killed while pause-victim was paused", seen == "paused=true", seen)
    # Restart ddd and inspect recovery
    start_ddd()
    time.sleep(1.5)
    # Note: wait a moment for any worker cleanup
    workers = [c for c in dind("ps", "-a", "--format", "{{.Names}}").splitlines() if c.startswith("ddd-worker-")]
    check("restart cleaned up orphaned worker containers after SIGKILL", not workers, workers)
    tmps = [f for f in list_backup_files() if ".tmp" in f]
    check("restart cleaned up leftover .tmp files after SIGKILL", not tmps, tmps)
    still_paused = dind("inspect", "-f", "{{.State.Paused}}", "pause-victim") == "true"
    check("pause-victim not left paused after SIGKILL recovery", not still_paused)
    if still_paused:
        dind("unpause", "pause-victim", check=False)

    # Verify fresh backup succeeds after crash recovery
    st2, j2 = api("POST", "/api/backup/container", {"container": "pause-victim", "scope": "full", "quiesce": "live"})
    res2 = wait_job(j2["job_id"], secs=90)
    check("fresh backup succeeds after SIGKILL recovery", res2.get("status") == "done", res2)

    # `docker stop` at the same moment: DDD lets go of the container and tidies up before it ends.
    _, sch = api("POST", "/api/schedules", {"id": "", "name": "CutOff", "target_kind": "container", "target_name": "pause-victim", "schedule": "24h", "quiesce_mode": "pause"})
    sid = sch["schedule"]["id"]
    api("POST", f"/api/schedules/{sid}/run")
    seen = kill_ddd_during_pause("""t=$(date +%s); docker stop ddd >/dev/null; t=$(( $(date +%s) - t ))
    echo "$(docker inspect -f '{{.State.ExitCode}}' ddd) $(docker inspect -f '{{.State.Paused}}' pause-victim) $([ $t -lt 9 ] && echo quick || echo ${t}s) $(docker ps -aq -f name=ddd-worker- | wc -l)" """)
    check("docker stop during a backup ends well: exit code, not paused, in time, no worker", seen == "0 false quick 0", seen)
    tmps = [f for f in list_backup_files() if ".tmp" in f]
    check("and leaves no partial archive", not tmps, tmps)
    # The host name is that of another container, which is not DDD.
    start_ddd(more=["--hostname", "pause-victim"])
    one = [s for s in api("GET", "/api/schedules")[1]["schedules"] if s["id"] == sid][0]
    check("the job says that it was cut off", one["last_status"] == "failed" and "was stopped" in one["last_error"], one)
    api("DELETE", f"/api/schedules/{sid}")
    _, j3 = api("POST", "/api/backup/container", {"container": "pause-victim", "scope": "full", "quiesce": "live"})
    r3 = wait_job(j3["job_id"], secs=90)
    check("DDD finds itself under the name of another container", r3.get("status") == "done" and r3.get("archive_name") in list_backup_files(), r3)

    # 2c. Direct restore rollback when worker is killed mid-unpack
    dind("run", "-d", "--name", "rollback-app", "-v", "rollback_vol:/data", "alpine:3.19", "sleep", "infinity")
    dind("exec", "rollback-app", "sh", "-c", "dd if=/dev/urandom of=/data/pack.bin bs=1M count=400 2>/dev/null && echo v1 > /data/ver.txt")
    _, jb = api("POST", "/api/backup/container", {"container": "rollback-app", "scope": "full"})
    rb_arc = wait_job(jb["job_id"])["archive_name"]
    # Mutate live data to v2, remove the container, start a direct restore, and kill its worker once the old files are set
    # aside and new ones are being written: only then is there something to roll back.
    dind("exec", "rollback-app", "sh", "-c", "echo precious-v2 > /data/ver.txt && rm -f /data/pack.bin")
    dind("rm", "-f", "rollback-app")
    _, jr = api("POST", "/api/restore/execute", {"archive_filename": rb_arc, "mode": "direct"})
    seen = on_host("sh", "-c", """
vol=$(docker volume inspect -f '{{.Mountpoint}}' rollback_vol)
n=0
while [ $n -lt 1000 ]; do
  if ls -d "$vol"/.ddd-previous-* >/dev/null 2>&1 && [ -e "$vol/pack.bin" ]; then
    pkill -STOP -f '[d]dd worker (restore|unpack)'; w=$(worker_ids) && docker kill -s KILL $w >/dev/null && echo killed
    exit 0
  fi
  n=$((n+1)); sleep 0.01
done
echo never-unpacking
""", check=False)
    check("restore worker was killed while it was unpacking", seen == "killed", seen)
    jr_done = wait_job(jr["job_id"], secs=60)
    check("killed direct restore is reported as failed", jr_done.get("status") == "failed", jr_done)
    left = dind("run", "--rm", "-v", "rollback_vol:/data:ro", "alpine:3.19", "sh", "-c", "cat /data/ver.txt; ls -A /data", check=False)
    check("killed direct restore put back exactly the old files", left.split() == ["precious-v2", "ver.txt"], left)


def chaos_restore_cut_off():
    print("\n== Chaos 2b: DDD Dies During a Restore ==", flush=True)
    dind("run", "-d", "--name", "cut-app", "-v", "cut_vol:/data", "-v", "cut_new:/more", "alpine:3.19", "sleep", "infinity")
    dind("exec", "cut-app", "sh", "-c", "dd if=/dev/urandom of=/data/pack.bin bs=1M count=400 2>/dev/null && echo v1 > /data/ver.txt && echo v1 > /more/ver.txt")
    _, jb = api("POST", "/api/backup/container", {"container": "cut-app", "scope": "full"})
    arc = wait_job(jb["job_id"])["archive_name"]
    dind("exec", "cut-app", "sh", "-c", "echo precious-v2 > /data/ver.txt && rm -f /data/pack.bin")
    dind("rm", "-f", "cut-app")
    dind("volume", "rm", "cut_new")
    healthy = lambda: wait("ddd healthy", lambda: api("GET", "/api/health")[1].get("ok"))
    look = lambda: dind("run", "--rm", "-v", "cut_vol:/data:ro", "alpine:3.19", "sh", "-c", "cat /data/ver.txt; ls -A /data", check=False).split()
    notes = lambda: on_backups("ls -A /b/.ddd/restoring 2>/dev/null || true").split()
    said = lambda: [json.loads(l) for l in read_meta_file("audit.jsonl").splitlines() if "was cut off when DDD stopped" in l]

    # DDD and its worker die while the old files are set aside and new ones are being written, as in a power cut.
    api("POST", "/api/restore/execute", {"archive_filename": arc, "mode": "direct"})
    seen = on_host("sh", "-c", """
vol=$(docker volume inspect -f '{{.Mountpoint}}' cut_vol)
n=0
while [ $n -lt 1000 ]; do
  if ls -d "$vol"/.ddd-previous-* >/dev/null 2>&1 && [ -e "$vol/pack.bin" ]; then
    pkill -STOP -f '[d]dd worker (restore|unpack)'; w=$(worker_ids) && docker kill -s KILL ddd $w >/dev/null && echo killed
    exit 0
  fi
  n=$((n+1)); sleep 0.01
done
echo never-unpacking
""", check=False)
    check("DDD was killed while a restore was unpacking", seen == "killed", seen)
    check("the restore left a note", len(notes()) == 1, notes())

    # Somebody starts a container on the half-unpacked volume before DDD is back.
    dind("run", "-d", "--name", "cut-user", "-v", "cut_vol:/data", "alpine:3.19", "sleep", "infinity")
    before = look()
    dind("start", "ddd")
    healthy()
    check("files that a container uses are left alone", look() == before and len(notes()) == 1, look())
    check("the log says what to do", said() and not said()[-1]["ok"] and "Stop it first" in said()[-1]["detail"], said())
    _, jw = api("POST", "/api/restore/execute", {"archive_filename": arc, "mode": "compose", "target_name": "cut-app"})
    refused = wait_job(jw["job_id"])
    check("and the same restore has to wait for it", refused.get("status") != "done" and look() == before and len(notes()) == 1, refused)
    dind("rm", "-f", "cut-user")
    dind("restart", "ddd")
    healthy()
    check("the next start puts back exactly the old files", look() == ["precious-v2", "ver.txt"], look())
    check("the new volume of that restore is gone", "cut_new" not in dind("volume", "ls", "-q").split())
    check("the note is gone and the log says so", not notes() and said()[-1]["ok"] and "old files were put back" in said()[-1]["detail"], said())

    # It dies when everything new is in place and some old contents are deleted already: now only forward is right.
    _, jr = api("POST", "/api/restore/execute", {"archive_filename": arc, "mode": "compose", "replace_volumes": True})
    done = wait_job(jr["job_id"])
    check("the restore works afterwards and leaves no note", done.get("status") == "done" and not notes(), done)
    dind("stop", "ddd")
    dind("run", "--rm", "-v", "cut_vol:/a", "-v", "cut_new:/b", "alpine:3.19", "sh", "-c", "mkdir /a/.ddd-previous-7 /b/.ddd-trash-7 && echo old > /a/.ddd-previous-7/ver.txt && echo old > /b/.ddd-trash-7/ver.txt")
    note = {"target": "cut-app", "archive": arc, "live": False, "binds": ["cut_vol:/dst/vol_0:rw", "cut_new:/dst/vol_1:rw"], "folders": ["/dst/vol_0", "/dst/vol_1"],
            "created": ["cut_new"], "finish": [{"dir": "/dst/vol_0", "name": ".ddd-previous-7"}, {"dir": "/dst/vol_1", "name": ".ddd-previous-7"}]}
    dind("run", "--rm", "-i", "-v", "ddd_backups:/b", "alpine:3.19", "sh", "-c", "cat > /b/.ddd/restoring/7.json", inp=json.dumps(note).encode())
    dind("start", "ddd")
    healthy()
    more = dind("run", "--rm", "-v", "cut_new:/data:ro", "alpine:3.19", "sh", "-c", "cat /data/ver.txt; ls -A /data").split()
    check("a restore that was complete is finished, not undone", look() == ["v1", "pack.bin", "ver.txt"] and more == ["v1", "ver.txt"] and not notes(), (look(), more))

    # The container was made already, but nothing had been finished.
    dind("stop", "ddd")
    dind("run", "--rm", "-v", "cut_vol:/a", "alpine:3.19", "sh", "-c", "mkdir /a/.ddd-previous-8 && echo older > /a/.ddd-previous-8/ver.txt")
    dind("create", "--name", "cut-app", "--label", f"ddd.restored_from={arc}", "-v", "cut_vol:/data", "alpine:3.19", "true")
    note.update(live=True, created=[], finish=[])
    dind("run", "--rm", "-i", "-v", "ddd_backups:/b", "alpine:3.19", "sh", "-c", "cat > /b/.ddd/restoring/8.json", inp=json.dumps(note).encode())
    dind("start", "ddd")
    healthy()
    check("its container that never ran goes with it", look() == ["older", "ver.txt"] and "cut-app" not in dind("ps", "-a", "--format", "{{.Names}}").split(), look())

    # A note that waited is dealt with before the next restore, and not after it.
    dind("run", "--rm", "-v", "cut_vol:/a", "alpine:3.19", "sh", "-c", "mkdir /a/.ddd-previous-9 && echo oldest > /a/.ddd-previous-9/ver.txt")
    note.update(live=False, created=["cut_new"], finish=[])
    dind("run", "--rm", "-i", "-v", "ddd_backups:/b", "alpine:3.19", "sh", "-c", "cat > /b/.ddd/restoring/9.json", inp=json.dumps(note).encode())
    _, jr = api("POST", "/api/restore/execute", {"archive_filename": arc, "mode": "direct"})
    done = wait_job(jr["job_id"])
    check("a restore ends what an earlier one left first", done.get("status") == "done" and not notes(), done)
    dind("stop", "-t", "0", "cut-app")
    dind("restart", "ddd")
    healthy()
    check("so that the next start changes nothing", look() == ["v1", "pack.bin", "ver.txt"] and "cut_new" in dind("volume", "ls", "-q").split(), look())

    # The worker that deletes the old files dies in the middle: those of one volume are partly gone, so nothing goes back.
    dind("rm", "-f", "cut-app")
    dind("run", "--rm", "-v", "cut_vol:/a", "-v", "cut_new:/b", "alpine:3.19", "sh", "-c", "echo v3 > /a/ver.txt; echo v3 > /b/ver.txt; mkdir /a/many; cd /a/many; seq 1 150000 | xargs touch")
    _, jr = api("POST", "/api/restore/execute", {"archive_filename": arc, "mode": "direct"})
    seen = on_host("sh", "-c", """
vol=$(docker volume inspect -f '{{.Mountpoint}}' cut_vol)
n=0
while [ $n -lt 2000 ]; do
  if ls -d "$vol"/.ddd-trash-* >/dev/null 2>&1; then pkill -STOP -f '[d]dd worker (restore|unpack)'; w=$(worker_ids) && docker kill -s KILL $w >/dev/null && echo killed; exit 0; fi
  n=$((n+1)); sleep 0.01
done
echo never
""", check=False)
    done = wait_job(jr["job_id"])
    more = lambda: dind("run", "--rm", "-v", "cut_new:/data:ro", "alpine:3.19", "sh", "-c", "cat /data/ver.txt; ls -A /data").split()
    check("the worker died while it deleted old files", seen == "killed", seen)
    check("the restore stands, and the rest is noted", done.get("status") == "done" and look()[0] == "v1" and more()[0] == "v1" and len(notes()) == 1, (done, look(), more()))
    dind("rm", "-f", "cut-app")
    dind("restart", "ddd")
    healthy()
    check("the next start deletes what is left", look() == ["v1", "pack.bin", "ver.txt"] and more() == ["v1", "ver.txt"] and not notes(), (look(), more()))

    # What a backup left out is moved from the old files to the new ones. DDD dies when half of it is over.
    dind("stop", "ddd")
    dind("run", "--rm", "-v", "cut_vol:/a", "alpine:3.19", "sh", "-c", """k=/a/.ddd-keeping-7; mkdir -p $k/media/films $k/cache /a/media/tv /a/cache; echo f > $k/media/films/f; echo tv > /a/media/tv/t; echo old > $k/ver.txt; echo c > $k/cache/c; echo c > /a/cache/b
echo '[{"path":"media/tv"},{"path":"media/films"},{"path":"cache"}]' > $k/.ddd-keep-list""")
    note.update(binds=["cut_vol:/dst/vol_0:rw"], folders=["/dst/vol_0"], created=[], finish=[{"dir": "/dst/vol_0", "name": ".ddd-previous-7"}])
    dind("run", "--rm", "-i", "-v", "ddd_backups:/b", "alpine:3.19", "sh", "-c", "cat > /b/.ddd/restoring/7.json", inp=json.dumps(note).encode())
    dind("start", "ddd")
    healthy()
    kept = dind("run", "--rm", "-v", "cut_vol:/data:ro", "alpine:3.19", "sh", "-c", "cd /data; find . -type f | sort").split()
    check("what the backup had left out all comes over at the next start", kept == ["./cache/b", "./cache/c", "./media/films/f", "./media/tv/t", "./pack.bin", "./ver.txt"] and look()[0] == "v1" and not notes(), kept)


def chaos_single_file():
    print("\n== Chaos 2d: A Restore Fails After It Replaced a File ==", flush=True)
    on_host("sh", "-c", "mkdir -p /srv/one && echo v1 > /srv/one/app.conf && echo mine > /srv/one/other")
    dind("run", "-d", "--init", "--name", "one-app", "-v", "/srv/one/app.conf:/app.conf", "-v", "one_vol:/data", "alpine:3.19", "sleep", "infinity")
    dind("exec", "one-app", "sh", "-c", "echo v1 > /data/ver.txt && dd if=/dev/urandom of=/data/pack.bin bs=1M count=400 2>/dev/null")
    _, jb = api("POST", "/api/backup/container", {"container": "one-app", "scope": "full"})
    arc = wait_job(jb["job_id"])["archive_name"]
    dind("exec", "one-app", "sh", "-c", "echo v2 > /data/ver.txt && rm /data/pack.bin && echo v2 > /app.conf")
    dind("rm", "-f", "one-app")
    look = lambda: (on_host("sh", "-c", "cat /srv/one/app.conf; ls -A /srv/one").split(), dind("run", "--rm", "-v", "one_vol:/data:ro", "alpine:3.19", "sh", "-c", "cat /data/ver.txt; ls -A /data").split())
    old = (["v2", "app.conf", "other"], ["v2", "ver.txt"])
    check("a file and a volume with newer contents", look() == old, look())
    for who in ("the worker", "DDD"):
        _, jr = api("POST", "/api/restore/execute", {"archive_filename": arc, "mode": "direct", "replace_folders": True})
        seen = on_host("sh", "-c", """
n=0
while [ $n -lt 1000 ]; do
  w=$(docker ps -q -f name=ddd-worker-rs-)
  if [ -n "$w" ] && [ "$(cat /srv/one/app.conf 2>/dev/null)" = v1 ]; then pkill -STOP -f '[d]dd worker (restore|unpack)'; docker kill -s KILL WHO $w >/dev/null && echo killed; exit 0; fi
  n=$((n+1)); sleep 0.01
done
echo never
""".replace("WHO", "ddd" if who == "DDD" else ""), check=False)
        check(f"{who} died after the file was replaced", seen == "killed", seen)
        if who == "DDD":
            dind("start", "ddd")
            wait("ddd healthy", lambda: api("GET", "/api/health")[1].get("ok"))
        else:
            wait_job(jr["job_id"])
        check("the file and the volume are as before", look() == old, look())
    done = wait_job(api("POST", "/api/restore/execute", {"archive_filename": arc, "mode": "direct", "replace_folders": True})[1]["job_id"])
    check("a restore that works leaves nothing beside the file", done.get("status") == "done" and look() == (["v1", "app.conf", "other"], ["v1", "pack.bin", "ver.txt"]), (done, look()))


def chaos_stack_together():
    print("\n== Chaos 2e: One Service of a Stack Cannot Be Restored ==", flush=True)
    load_image("postgres:15-alpine")
    on_host("sh", "-c", "mkdir -p /srv/st && echo v1 > /srv/st/app.conf")
    dind("run", "--name", "maker", "alpine:3.19", "touch", "/made-here")
    dind("commit", "maker", "own-app:1")
    dind("rm", "maker")
    dind("network", "create", "duo_default")
    lab = lambda s, dep="": ["--label", "com.docker.compose.project=duo", "--label", f"com.docker.compose.service={s}", *(["--label", f"com.docker.compose.depends_on={dep}"] if dep else [])]
    run = lambda s, dep, *more: dind("run", "-d", "--name", f"duo-{s}", "--network", "duo_default", *lab(s, dep), *more)
    names = ["duo-db", "duo-web", "duo-tail"]
    run("db", "", "-e", "POSTGRES_PASSWORD=x", "-v", "duo_pg:/var/lib/postgresql/data", "postgres:15-alpine")
    run("web", "db:service_started:false", "--init", "-v", "duo_web:/data", "-v", "duo_both:/both", "-v", "/srv/st/app.conf:/app.conf", "own-app:1", "sleep", "infinity")
    run("tail", "web:service_started:false", "--init", "-v", "duo_tail:/data", "-v", "duo_both:/both", "alpine:3.19", "sleep", "infinity")
    sql = lambda q: dind("exec", "duo-db", "psql", "-h", "127.0.0.1", "-U", "postgres", "-Atc", q)
    wait("postgres", lambda: sql("select 1") == "1")
    sql("create table o(v text)")
    sql("insert into o values('v1')")
    dind("exec", "duo-web", "sh", "-c", "echo v1 > /data/v; echo v1 > /both/v; dd if=/dev/urandom of=/data/big bs=1M count=300 2>/dev/null")
    dind("exec", "duo-tail", "sh", "-c", "echo v1 > /data/v")
    _, jb = api("POST", "/api/backup/stack", {"stack": "duo", "containers": names, "include_image": "never"})
    arc = wait_job(jb["job_id"])["archive_name"]
    sql("update o set v='v2'")
    dind("exec", "duo-web", "sh", "-c", "echo v2 > /data/v; echo v2 > /both/v; echo v2 > /app.conf; rm /data/big")
    dind("exec", "duo-tail", "sh", "-c", "echo v2 > /data/v")
    dind("stop", "duo-db")
    dind("rm", "-f", *names)
    healthy = lambda: wait("ddd healthy", lambda: api("GET", "/api/health")[1].get("ok"))

    def files():
        mounts = [x for v in ("web", "both", "tail") for x in ("-v", f"duo_{v}:/{v}:ro")]
        out = dind("run", "--rm", *mounts, "alpine:3.19", "sh", "-c", "cat /web/v /both/v /tail/v; ls -A /web /both /tail | grep -v :").split()
        return out + on_host("sh", "-c", "cat /srv/st/app.conf; ls -A /srv/st").split()

    def rows():
        dind("run", "-d", "--name", "peek", "-v", "duo_pg:/var/lib/postgresql/data", "postgres:15-alpine")
        ask = lambda: dind("exec", "peek", "psql", "-h", "127.0.0.1", "-U", "postgres", "-Atc", "select v from o")
        try:
            wait("the old database", ask, 30)
            return ask()
        finally:
            dind("stop", "peek", check=False)
            dind("rm", "-f", "peek", check=False)

    here = lambda: [n for n in dind("ps", "-a", "--format", "{{.Names}}").split() if n.startswith("duo-")]
    old = ["v2", "v2", "v2", "v", "v", "v", "v2", "app.conf"]
    as_before = lambda: files() == old and here() == [] and not on_backups("ls -A /b/.ddd/restoring 2>/dev/null || true")
    req = {"archive_filename": arc, "mode": "direct", "replace_folders": True, "db_source": "dump"}
    begin = lambda **more: api("POST", "/api/restore/stack/execute", {**req, **more})[1]["job_id"]
    result = lambda jid: json.loads(wait_job(jid, 120).get("result_json") or "{}")
    # Do something as soon as the big volume is being filled.
    unpacking = lambda what: on_host("sh", "-c", """
vol=$(docker volume inspect -f '{{.Mountpoint}}' duo_web); n=0
while [ $n -lt 4000 ]; do
  if [ -e "$vol/big" ] && ls -d "$vol"/.ddd-previous-* >/dev/null 2>&1; then WHAT; echo hit; exit 0; fi
  n=$((n+1)); sleep 0.01
done
echo never
""".replace("WHAT", what), check=False).split()[-1]
    check("the stack has newer data than its backup", files() == old, files())

    image = dind("inspect", "-f", "{{.Id}}", "own-app:1")
    dind("save", "-o", "/tmp/own.tar", "own-app:1")
    dind("rmi", "own-app:1")
    r = result(begin())
    check("a missing image stops the stack before anything changes", not r["ok"] and r["undone"] and "Nothing was changed" in r["error"] and as_before(), (r.get("error"), files(), here()))
    dind("load", "-i", "/tmp/own.tar")

    jid = begin()
    hit = unpacking("pkill -STOP -f '[d]dd worker (restore|unpack)'; w=$(worker_ids) && docker kill -s KILL $w >/dev/null")
    r = result(jid)
    check("a service that cannot be unpacked puts the whole stack back", hit == "hit" and r["undone"] and "duo-web" in r["error"] and as_before(), (hit, r.get("error"), files(), here()))
    check("also the database that was loaded before it", rows() == "v2")

    jid = begin()
    hit = unpacking("docker create --name duo-tail alpine:3.19 true >/dev/null")
    r = result(jid)
    dind("rm", "duo-tail")
    check("so does a container that cannot be created", hit == "hit" and r["undone"] and "duo-tail" in r["error"] and as_before(), (hit, r.get("error"), files(), here()))

    begin()
    hit = unpacking("pkill -STOP -f '[d]dd worker (restore|unpack)'; w=$(worker_ids) && docker kill -s KILL ddd $w >/dev/null")
    dind("start", "ddd")
    healthy()
    check("when DDD dies, its next start puts the whole stack back", hit == "hit" and as_before(), (hit, files(), here()))
    check("with the database", rows() == "v2")

    begin()
    hit = on_host("sh", "-c", """
dir=$(docker volume inspect -f '{{.Mountpoint}}' ddd_backups)/.ddd/restoring; n=0
while [ $n -lt 6000 ]; do
  if ls "$dir"/*.commit >/dev/null 2>&1; then docker kill -s KILL ddd >/dev/null; docker kill $(docker ps -q -f name=ddd-worker-rs-) >/dev/null 2>&1; echo hit; exit 0; fi
  n=$((n+1)); sleep 0.01
done
echo never
""", check=False)
    dind("start", "ddd")
    healthy()
    new = ["v1", "v1", "v1", "big", "v", "v", "v", "v1", "app.conf"]
    left = on_backups("ls -A /b/.ddd/restoring")
    check("when all was there already, it finishes the stack", hit == "hit" and sorted(files()) == sorted(new) and sorted(here()) == sorted(names) and not left, (hit, files(), here(), left))
    dind("start", "duo-db")
    wait("postgres", lambda: sql("select 1") == "1")
    check("with the database of the backup", sql("select v from o") == "v1")
    dind("stop", "duo-db")
    dind("rm", "-f", *names)

    r = result(begin())
    check("a stack that can be restored is, over older data", r["ok"] and sorted(files()) == sorted(new) and sql("select v from o") == "v1", (r.get("error"), files()))
    dind("stop", "duo-db")
    dind("rm", "-f", *names)

    dind("run", "--rm", "-v", "duo_tail:/d", "alpine:3.19", "sh", "-c", "echo v2 > /d/v")
    dind("rmi", "own-app:1")
    r = result(begin(if_one_fails="keep"))
    check("who wants to keeps what worked", not r["ok"] and not r["undone"] and sorted(here()) == ["duo-db", "duo-tail"] and sql("select v from o") == "v1", (r.get("error"), here()))
    dind("rm", "-f", *here())
    dind("volume", "rm", "duo_pg", "duo_web", "duo_tail", "duo_both")
    on_host("rm", "-rf", "/srv/st")
    r = result(begin(replace_folders=False))
    check("on an empty computer that is the default", not r["ok"] and not r["undone"] and sorted(here()) == ["duo-db", "duo-tail"], (r.get("error"), here()))
    dind("rm", "-f", *here())
    dind("volume", "rm", "duo_pg", "duo_tail", "duo_both", check=False)
    r = result(begin(replace_folders=False, if_one_fails="undo"))
    vols = [v for v in dind("volume", "ls", "-q").split() if v.startswith("duo_")]
    check("there, undo leaves nothing", r["undone"] and not here() and not vols, (r.get("error"), here(), vols))


def chaos_stack_of_old_and_new():
    print("\n== Chaos 2f: DDD Dies After a Stack Is Complete ==", flush=True)
    lab = lambda s: ["--label", "com.docker.compose.project=mix", "--label", f"com.docker.compose.service={s}", *(["--label", "com.docker.compose.depends_on=new:service_started:false,bare:service_started:false"] if s == "old" else [])]
    # The one with many old files needs the others, so it is filled last, and its old files are deleted first.
    names = ["mix-old", "mix-new", "mix-bare"]
    dind("run", "-d", "--init", "--name", "mix-old", *lab("old"), "-v", "mix_old:/data", "alpine:3.19", "sleep", "infinity")
    dind("run", "-d", "--init", "--name", "mix-new", *lab("new"), "-v", "mix_new:/data", "alpine:3.19", "sleep", "infinity")
    dind("run", "-d", "--init", "--name", "mix-bare", *lab("bare"), "alpine:3.19", "sleep", "infinity")
    for c in names[:2]:
        dind("exec", c, "sh", "-c", "echo v1 > /data/v")
    _, jb = api("POST", "/api/backup/stack", {"stack": "mix", "containers": names, "include_image": "never"})
    arc = wait_job(jb["job_id"])["archive_name"]
    # Deleting this many old files takes a moment, and that is when DDD is killed.
    dind("exec", "mix-old", "sh", "-c", "echo v2 > /data/v; mkdir /data/many; cd /data/many; seq 1 100000 | xargs touch")
    dind("rm", "-f", *names)
    dind("volume", "rm", "mix_new")
    api("POST", "/api/restore/stack/execute", {"archive_filename": arc, "mode": "direct"})
    hit = on_host("sh", "-c", """
dir=$(docker volume inspect -f '{{.Mountpoint}}' ddd_backups)/.ddd/restoring; n=0
while [ $n -lt 3000 ]; do
  if ls "$dir"/*.commit >/dev/null 2>&1; then docker kill -s KILL ddd >/dev/null; docker kill $(docker ps -q -f name=ddd-worker-rs-) >/dev/null 2>&1; ls "$dir" | grep -c json; exit 0; fi
  n=$((n+1)); sleep 0.01
done
echo never
""", check=False)
    check("DDD was killed while all of the stack was still noted", hit == "3", hit)
    dind("start", "ddd")
    wait("ddd healthy", lambda: api("GET", "/api/health")[1].get("ok"))
    look = lambda v: dind("run", "--rm", "-v", f"{v}:/d:ro", "alpine:3.19", "sh", "-c", "cat /d/v; ls -A /d").split()
    here = sorted(n for n in dind("ps", "-a", "--format", "{{.Names}}").split() if n.startswith("mix-"))
    left = on_backups("ls -A /b/.ddd/restoring")
    check("the next start keeps every service, also those that replaced nothing", here == sorted(names) and "mix_new" in dind("volume", "ls", "-q").split() and look("mix_new") == ["v1", "v"], (here, look("mix_new")))
    check("and deletes the old files", look("mix_old") == ["v1", "v"] and not left, (look("mix_old"), left))
    dind("rm", "-f", *names)


def chaos_nested_undone():
    print("\n== Chaos 2g: A Stack With a Folder in a Folder Is Undone ==", flush=True)
    dep = {"in": "", "out": "", "tail": "in:service_started:false,out:service_started:false"}
    names = [f"fold-{s}" for s in dep]
    lab = lambda s: ["--label", "com.docker.compose.project=fold", "--label", f"com.docker.compose.service={s}", "--label", f"com.docker.compose.depends_on={dep[s]}"]
    on_host("sh", "-c", "mkdir -p /srv/fold/sub; echo v1 > /srv/fold/a; echo v1 > /srv/fold/sub/b")
    dind("run", "-d", "--init", "--name", "fold-in", *lab("in"), "-v", "/srv/fold/sub:/d", "alpine:3.19", "sleep", "infinity")
    dind("run", "-d", "--init", "--name", "fold-out", *lab("out"), "-v", "/srv/fold:/d", "alpine:3.19", "sleep", "infinity")
    dind("run", "-d", "--init", "--name", "fold-tail", *lab("tail"), "-v", "fold_tail:/d", "alpine:3.19", "sleep", "infinity")
    dind("exec", "fold-tail", "dd", "if=/dev/urandom", "of=/d/big", "bs=1M", "count=400")
    _, jb = api("POST", "/api/backup/stack", {"stack": "fold", "containers": names, "include_image": "never"})
    arc = wait_job(jb["job_id"])["archive_name"]
    dind("exec", "fold-tail", "sh", "-c", "rm /d/big; echo v2 > /d/c")
    dind("rm", "-f", *names)
    on_host("sh", "-c", "echo v2 > /srv/fold/a; echo v2 > /srv/fold/sub/b; echo mine > /srv/fold/only")
    look = lambda: on_host("sh", "-c", "cd /srv/fold; cat a sub/b only; ls -A . sub; ls -A $(docker volume inspect -f '{{.Mountpoint}}' fold_tail)").split()
    old = look()
    notes = lambda: on_backups("ls -A /b/.ddd/restoring 2>/dev/null || true").split()

    def cut(before=""):
        """Kill the worker while it fills the last volume. `before`: what happens to the old files first."""
        jid = api("POST", "/api/restore/stack/execute", {"archive_filename": arc, "mode": "direct", "replace_folders": True})[1]["job_id"]
        hit = on_host("sh", "-c", """
vol=$(docker volume inspect -f '{{.Mountpoint}}' fold_tail); n=0
while [ $n -lt 4000 ]; do
  if [ -e "$vol/big" ] && ls -d "$vol"/.ddd-previous-* >/dev/null 2>&1; then
    pkill -STOP -f '[d]dd worker (restore|unpack)'; BEFORE w=$(worker_ids) && docker kill -s KILL $w >/dev/null && echo hit; exit 0
  fi
  n=$((n+1)); sleep 0.01
done
echo never
""".replace("BEFORE", before), check=False)
        return hit, json.loads(wait_job(jid, 120).get("result_json") or "{}")

    hit, r = cut()
    check("both folders are as they were, with every old file", hit == "hit" and r.get("undone") and look() == old and not notes(), (hit, r.get("error"), look(), notes()))

    # A file that nobody can move
    hit, r = cut('chattr +i "$vol"/.ddd-previous-*/c;')
    check("DDD does not claim that all is back when it is not", hit == "hit" and r.get("undone") is False and "except" in r.get("error", "") and len(notes()) == 1, (hit, r.get("error"), notes()))
    on_host("sh", "-c", "chattr -i $(docker volume inspect -f '{{.Mountpoint}}' fold_tail)/.ddd-*/c")
    dind("restart", "ddd")
    wait("ddd healthy", lambda: api("GET", "/api/health")[1].get("ok"))
    check("and puts the rest back when it can", look() == old and not notes(), (look(), notes()))


def chaos_command_beside():
    print("\n== Chaos 2h: DDD Restarts While a Command Elsewhere Works ==", flush=True)
    dind("run", "-d", "--init", "--name", "side-app", "-v", "side_vol:/data", "alpine:3.19", "sleep", "infinity")
    dind("exec", "side-app", "sh", "-c", "dd if=/dev/urandom of=/data/big bs=1M count=600 2>/dev/null; echo v1 > /data/v")
    status = lambda: dind("inspect", "-f", "{{.State.Status}}", "side-app")
    up = lambda: wait("ddd healthy", lambda: api("GET", "/api/health")[1].get("ok"))

    def beside(*words):
        dind("rm", "-f", "side-ddd", check=False)
        dind("run", "-d", "--name", "side-ddd", "-v", "/var/run/docker.sock:/var/run/docker.sock", "-v", "ddd_backups:/backups", IMAGE, *words)

    def restart_while(what, script):
        """Restart DDD as soon as `script` says that the command is in the middle of it. The worker holds still meanwhile."""
        hit = on_host("sh", "-c", f"""
n=0
while [ $n -lt 3000 ]; do
  if {script}; then pkill -STOP -f '[d]dd worker {what}'; docker restart -t 1 ddd >/dev/null; echo hit; exit 0; fi
  n=$((n+1)); sleep 0.01
done
echo never
""", check=False)
        up()
        time.sleep(3)
        return hit

    # A backup that holds its container
    beside("backup", "side-app", "--quiesce", "pause")
    hit = restart_while("backup", """[ "$(docker inspect -f '{{.State.Status}}' side-app)" = paused ] && docker ps -q -f name=ddd-worker-bk- | grep -q .""")
    check("a start leaves the worker of another command alone, and its container paused", hit == "hit" and status() == "paused" and dind("ps", "-q", "-f", "name=ddd-worker-bk-"), (hit, status()))
    on_host("pkill", "-CONT", "-f", "[d]dd worker backup")
    code = dind("wait", "side-ddd")
    made = json.loads(dind("logs", "side-ddd").splitlines()[-1])
    check("the backup is complete, and the container runs", code == "0" and made["ok"] and made["verified"] and status() == "running", (code, made))

    # The same, but the command dies: then DDD puts it right by itself, without another start.
    beside("backup", "side-app", "--quiesce", "pause")
    hit = restart_while("backup", """[ "$(docker inspect -f '{{.State.Status}}' side-app)" = paused ] && docker ps -q -f name=ddd-worker-bk- | grep -q .""")
    check("the container waits for its backup", hit == "hit" and status() == "paused", (hit, status()))
    dind("kill", "side-ddd")
    wait("side-app goes on", lambda: status() == "running")
    check("when the command dies, DDD ends its worker and lets the container go on", not dind("ps", "-aq", "-f", "name=ddd-worker-"))

    # A restore
    dind("exec", "side-app", "sh", "-c", "echo v2 > /data/v; rm /data/big")
    dind("rm", "-f", "side-app")
    half_way = """vol=$(docker volume inspect -f '{{.Mountpoint}}' side_vol); [ -e "$vol/big" ] && ls -d "$vol"/.ddd-previous-* >/dev/null 2>&1"""
    beside("restore", made["archive_name"], "--mode", "direct")
    hit = restart_while("(restore|unpack)", half_way)
    check("neither does it stop a restore", hit == "hit" and dind("ps", "-q", "-f", "name=ddd-worker-rs-"), hit)
    on_host("pkill", "-CONT", "-f", "[d]dd worker (restore|unpack)")
    code = dind("wait", "side-ddd")
    check("which brings everything back", code == "0" and dind("exec", "side-app", "sh", "-c", "cat /data/v; ls -A /data").split() == ["v1", "big", "v"], (code, dind("logs", "side-ddd")))

    # The same, but the command dies. Its worker lives on and has the volume, so it has to go before the old files come back.
    dind("exec", "side-app", "sh", "-c", "echo v2 > /data/v; rm /data/big")
    dind("rm", "-f", "side-app")
    beside("restore", made["archive_name"], "--mode", "direct")
    hit = restart_while("(restore|unpack)", half_way)
    # Not with a container: DDD puts nothing back into a volume that one uses.
    look = lambda: on_host("sh", "-c", "cd $(docker volume inspect -f '{{.Mountpoint}}' side_vol); cat v; ls -A", check=False).split()
    check("the restore is cut off half way", hit == "hit" and "big" in look(), (hit, look()))
    dind("kill", "side-ddd")
    try:
        wait("the old files are back", lambda: look() == ["v2", "v"], 30)
    except Exception:
        pass
    check("when the command dies, DDD ends its worker and undoes the restore", look() == ["v2", "v"] and not dind("ps", "-aq", "-f", "name=ddd-worker-"), look())
    check("no note of it is left", not on_backups("ls /b/.ddd/restoring 2>/dev/null || true"))

    # What a restore test of another DDD has made
    for name, owner in (("drill-of-other", dind("inspect", "-f", "{{.Id}}", dind("run", "-d", "--name", "other-ddd", "alpine:3.19", "sleep", "infinity"))), ("drill-of-nobody", "gone")):
        dind("run", "-d", "--name", name, "--label", "ddd.drill=true", "--label", f"ddd.owner={owner}", "alpine:3.19", "sleep", "infinity")
    dind("restart", "ddd")
    up()
    left = dind("ps", "-a", "--format", "{{.Names}}", "-f", "name=drill-of-")
    check("a start removes only the restore tests of those who are gone", left == "drill-of-other", left)
    dind("rm", "-f", "side-ddd", "drill-of-other", "other-ddd")


def chaos_not_a_worker():
    print("\n== Chaos 2i: A Container That Is Only Called Like a Worker ==", flush=True)
    lab = ["--label", "com.docker.compose.project=ddd", "--label", "com.docker.compose.service=worker"]
    dind("run", "-d", "--init", "--name", "ddd-worker-1", *lab, "-v", "/data", "alpine:3.19", "sleep", "infinity")
    dind("volume", "create", "ddd-worker-dump-mine")
    dind("run", "-d", "--name", "ddd-worker-rs-left-1", "--label", "ddd.worker=true", "--label", "ddd.owner=gone", "alpine:3.19", "sleep", "infinity")
    dind("volume", "create", "--label", "ddd.owner=gone", "ddd-worker-dump-left")
    dind("restart", "-t", "1", "ddd")
    wait("ddd healthy", lambda: api("GET", "/api/health")[1].get("ok"))
    names = dind("ps", "--format", "{{.Names}}").split()
    vols = dind("volume", "ls", "-q").split()
    check("a start leaves service 'worker' of a project 'ddd' alone, and removes a real worker", "ddd-worker-1" in names and "ddd-worker-rs-left-1" not in names, names)
    check("the same for volumes", "ddd-worker-dump-mine" in vols and "ddd-worker-dump-left" not in vols, vols)
    check("DDD shows that container", "ddd-worker-1" in json.dumps(api("GET", "/api/containers")[1]))
    dind("rm", "-fv", "ddd-worker-1")
    dind("volume", "rm", "ddd-worker-dump-mine")


def chaos_used_since():
    print("\n== Chaos 2j: Somebody Used the Files After a Restore Was Cut Off ==", flush=True)
    healthy = lambda: wait("ddd healthy", lambda: api("GET", "/api/health")[1].get("ok"))
    notes = lambda: on_backups("ls -A /b/.ddd/restoring 2>/dev/null || true").split()
    said = lambda what: [json.loads(l) for l in read_meta_file("audit.jsonl").splitlines() if what in l and "was cut off when DDD stopped" in l]
    in_vol = lambda vol, script: dind("run", "--rm", "-v", f"{vol}:/d", "alpine:3.19", "sh", "-c", script)
    look = lambda vol: in_vol(vol, "cat /d/v; ls -A /d").split()
    now = int(time.time())

    def leave(num, target, **more):
        """What a restore leaves that is cut off half way: old files set aside, new ones beside them, and a note."""
        note = {"target": target, "archive": "x_1.tar.gz", "live": False, "binds": [f"{target}:/dst/vol_0:rw"], "folders": ["/dst/vol_0"], "created": [], "made": now,
                "tracked": True, "begun": True, "had": ["/dst/vol_0"], **more}
        return f"/b/.ddd/restoring/{num}.json", json.dumps(note)

    def put(path, text):
        # In one step, as DDD does: it may read the folder at any moment.
        dind("run", "--rm", "-i", "-v", "ddd_backups:/b", "alpine:3.19", "sh", "-c", f"mkdir -p /b/.ddd/restoring; cat > /b/.ddd/n && mv /b/.ddd/n {path}", inp=text.encode())

    dind("run", "-d", "--init", "--name", "since-bare", "-v", "since_bare:/d", "alpine:3.19", "sleep", "infinity")
    dind("exec", "since-bare", "sh", "-c", "echo v1 > /d/v")
    arc = wait_job(api("POST", "/api/backup/container", {"container": "since-bare", "scope": "full"})[1]["job_id"])["archive_name"]
    dind("rm", "-f", "since-bare")
    dind("stop", "-t", "1", "ddd")
    for vol in ("since_ran", "since_gone", "since_quiet", "since_bare"):
        in_vol(vol, "mkdir /d/.ddd-previous-7 && echo old > /d/.ddd-previous-7/v && echo half > /d/v")
    # One is used by a container that is still there, one by a container that is gone, one by nobody. One has no note.
    dind("run", "--name", "since-app", "-v", "since_ran:/d", "alpine:3.19", "sh", "-c", "echo precious > /d/v")
    # DDD itself renews its marks for as long as it works. What changes a minute after the last one is not its work.
    time.sleep(62)
    in_vol("since_gone", "echo precious > /d/v")
    in_vol("since_bare", "echo precious > /d/v")
    mine = in_vol("since_new", "echo precious > /d/v; ls /d")
    check("there is newer data", mine == "v" and look("since_gone")[0] == "precious")
    for num, vol, more in ((7, "since_ran", {}), (6, "since_gone", {}), (5, "since_quiet", {}), (4, "since_new", {"folders": [], "had": [], "created": ["since_new"]})):
        path, text = leave(num, vol, **more)
        put(path, text)
        on_backups(f"touch -d @{now} {path}")
    on_host("sh", "-c", "rm -rf /srv/usb; mkdir -p /srv/usb_dir")
    path, text = leave(3, "since_usb", binds=["/srv/usb/photos:/dst/vol_0:rw"])
    put(path, text)
    path, text = leave(2, "since_mount", binds=["/srv/usb_dir:/dst/vol_0:rw"])
    put(path, text)
    dind("start", "ddd")
    healthy()
    check("what nobody used is undone", look("since_quiet") == ["old", "v"], look("since_quiet"))
    check("files stay that a container wrote", look("since_ran") == ["precious", ".ddd-previous-7", "v"] and "since-app" in said("since_ran")[-1]["detail"], (look("since_ran"), said("since_ran")))
    check("also when that container is gone", look("since_gone") == ["precious", ".ddd-previous-7", "v"] and not said("since_gone")[-1]["ok"], (look("since_gone"), said("since_gone")))
    check("a new volume that is in use stays", look("since_new") == ["precious", "v"], said("since_new"))
    check("a folder whose drive is missing is waited for, and Docker makes none", not said("since_usb")[-1]["ok"] and on_host("sh", "-c", "ls -A /srv/usb 2>/dev/null || true") == "", said("since_usb"))
    check("so is one that is empty although it held files", not said("since_mount")[-1]["ok"] and "empty" in said("since_mount")[-1]["detail"], said("since_mount"))
    check("only those that wait keep a note", sorted(notes()) == ["2.json", "3.json", "6.json", "7.json"], notes())

    # The next restore of anything else does not touch them either.
    again = lambda: wait_job(api("POST", "/api/restore/execute", {"archive_filename": arc, "mode": "compose", "replace_volumes": True})[1]["job_id"])
    done = again()
    check("a restore does not bring old files back over newer ones, also without a note", done.get("status") == "failed" and ".ddd-previous-" in str(done) and look("since_bare") == ["precious", ".ddd-previous-7", "v"], (done, look("since_bare")))
    check("and leaves the others as they are", look("since_ran")[0] == "precious" and look("since_gone")[0] == "precious" and len(notes()) == 4, notes())
    in_vol("since_bare", "rm -r /d/.ddd-previous-7")
    check("it works once the user has chosen", again().get("status") == "done" and look("since_bare") == ["v1", "v"], look("since_bare"))

    # The user keeps the newer files of one and goes back to the older ones of the other. The drives come back.
    in_vol("since_ran", "rm -r /d/.ddd-previous-7")
    in_vol("since_gone", "rm /d/v")
    on_host("sh", "-c", "mkdir -p /srv/usb/photos/.ddd-previous-7 /srv/usb_dir/.ddd-previous-7; echo old | tee /srv/usb/photos/.ddd-previous-7/v /srv/usb_dir/.ddd-previous-7/v; echo half | tee /srv/usb/photos/v /srv/usb_dir/v")
    dind("restart", "-t", "1", "ddd")
    healthy()
    check("then nothing waits any more", not notes() and look("since_ran") == ["precious", "v"] and look("since_gone") == ["old", "v"], (notes(), look("since_ran"), look("since_gone")))
    drives = on_host("sh", "-c", "cat /srv/usb/photos/v /srv/usb_dir/v; ls -A /srv/usb/photos /srv/usb_dir | grep -v :").split()
    check("and the drives are as before", drives == ["old", "old", "v", "v"], drives)

    # A command that is killed while DDD runs is not left for the next start.
    in_vol("since_quiet", "mkdir /d/.ddd-previous-9 && mv /d/v /d/.ddd-previous-9/v && echo half > /d/v")
    path, text = leave(8, "since_quiet", made=int(time.time()))
    put(path, text)
    try:
        wait("the running DDD to undo it", lambda: not notes(), 30)
    except Exception:
        pass
    check("a running DDD undoes a restore that was cut off, without a restart", not notes() and look("since_quiet") == ["old", "v"], (notes(), look("since_quiet")))
    dind("rm", "since-app")
    on_host("rm", "-rf", "/srv/usb", "/srv/usb_dir")


def chaos_answer_lost():
    print("\n== Chaos 2k: Docker's Answer Gets Lost ==", flush=True)
    dind("run", "-d", "--init", "--name", "lost-app", "-v", "lost_vol:/d", "alpine:3.19", "sleep", "infinity")
    dind("exec", "lost-app", "sh", "-c", "echo v1 > /d/v")
    arc = wait_job(api("POST", "/api/backup/container", {"container": "lost-app", "scope": "full"})[1]["job_id"])["archive_name"]
    dind("rm", "-f", "lost-app")
    load_image("python:3-alpine")
    # Stands between DDD and Docker. The first restore worker starts, and then its start or its end is not answered as it should be.
    proxy = r"""
import os, re, socket, sys, threading, time
path, real, how = "/p/docker.sock", "/var/run/docker.sock", sys.argv[1]
if os.path.exists(path): os.unlink(path)
s = socket.socket(socket.AF_UNIX); s.bind(path); s.listen(64)
left = [3 if how == "wait" else 1]
def pump(a, b):
    try:
        while (d := a.recv(65536)): b.sendall(d)
    except OSError: pass
    try: b.shutdown(socket.SHUT_WR)
    except OSError: pass
def serve(c):
    head = c.recv(65536); line = head.split(b"\r\n", 1)[0]
    d = socket.socket(socket.AF_UNIX); d.connect(real); d.sendall(head)
    if left[0] and (b"/" + how.encode() + b" ") in line:
        i = re.search(rb"/containers/([0-9a-f]+)/", line).group(1)
        q = socket.socket(socket.AF_UNIX); q.connect(real); q.sendall(b"GET /containers/" + i + b"/json HTTP/1.0\r\n\r\n")
        text = b""
        while (more := q.recv(65536)): text += more
        if b"/ddd-worker-rs-" in text:
            # The worker is at work after its start, and done when its end is known.
            left[0] -= 1; got = d.recv(65536)
            while how == "wait" and b"StatusCode" not in got: got += d.recv(65536)
            time.sleep(1)
            if how == "start": c.sendall(b"HTTP/1.1 504 Gateway Timeout\r\nContent-Length: 0\r\n\r\n")
            print("dropped", flush=True); c.close(); return
    threading.Thread(target=pump, args=(c, d), daemon=True).start(); pump(d, c); c.close(); d.close()
while True: threading.Thread(target=serve, args=(s.accept()[0],), daemon=True).start()
"""
    for how, status, want in (("wait", "done", ["v1", "v"]), ("start", "failed", ["v2", "v"])):
        dind("run", "--rm", "-v", "lost_vol:/d", "alpine:3.19", "sh", "-c", "echo v2 > /d/v")
        dind("rm", "-f", "proxy", check=False)
        dind("run", "-d", "--name", "proxy", "-v", "/var/run/docker.sock:/var/run/docker.sock", "-v", "lost_sock:/p", "python:3-alpine", "python", "-c", proxy, how)
        wait("the proxy", lambda: dind("run", "--rm", "-v", "lost_sock:/p", "alpine:3.19", "ls", "/p") == "docker.sock")
        out = dind("run", "--rm", "-v", "lost_sock:/var/run", "-v", "ddd_backups:/backups", IMAGE, "restore", arc, "--mode", "compose", "--replace-volumes", check=False)
        lost = dind("logs", "proxy").count("dropped")
        files = dind("run", "--rm", "-v", "lost_vol:/d", "alpine:3.19", "sh", "-c", "cat /d/v; ls -A /d").split()
        left = on_backups("ls -A /b/.ddd/restoring")
        check(f"when the answer to '{how}' is lost, the restore is {status} and nothing is left half done", lost and out.startswith("Restored") == (status == "done") and files == want and not left, (lost, out, files, left))
    dind("rm", "-f", "proxy")


def chaos_port_in_use():
    print("\n== Chaos 2c: Somebody Has the Port ==", flush=True)
    dind("run", "-d", "--name", "port-app", "-p", "9000:80", "-v", "port_vol:/data", "alpine:3.19", "sh", "-c", "echo v1 > /data/ver.txt; sleep infinity")
    _, jb = api("POST", "/api/backup/container", {"container": "port-app", "scope": "full"})
    arc = wait_job(jb["job_id"])["archive_name"]
    dind("exec", "port-app", "sh", "-c", "echo v2 > /data/ver.txt")
    dind("rm", "-f", "port-app")
    look = lambda: dind("run", "--rm", "-v", "port_vol:/data:ro", "alpine:3.19", "cat", "/data/ver.txt")
    restore = lambda: wait_job(api("POST", "/api/restore/execute", {"archive_filename": arc, "mode": "direct"})[1]["job_id"])
    dind("run", "-d", "--name", "port-thief", "-p", "9000:80", "alpine:3.19", "sleep", "infinity")
    done = restore()
    check("a port in use stops the restore before it changes data", done.get("status") == "failed" and "port-thief" in str(done) and look() == "v2", done)
    dind("rm", "-f", "port-thief")
    dind("run", "-d", "--name", "port-other", "-p", "9000:80/udp", "alpine:3.19", "sleep", "infinity")
    done = restore()
    check("the same number for UDP does not", done.get("status") == "done" and look() == "v1", done)
    dind("rm", "-f", "port-app", "port-other")


def chaos_guarded_restores():
    print("\n== Chaos 2l: Restores That Would Cost Something Ask First ==", flush=True)
    sh_in = lambda vol, script: dind("run", "--rm", "-v", f"{vol}:/data", "alpine:3.19", "sh", "-c", script)

    def back_up(name, **more):
        _, j = api("POST", "/api/backup/container", {"container": name, "scope": "full", **more})
        return wait_job(j["job_id"])["archive_name"]

    def restore(arc, mode, **more):
        code, j = api("POST", "/api/restore/execute", {"archive_filename": arc, "mode": mode, **more})
        return wait_job(j["job_id"]) if isinstance(j, dict) and j.get("job_id") else {"status": f"refused {code}", "error": str(j)}

    # Files for a compose project go into volumes that somebody may still need.
    dind("run", "-d", "--init", "--name", "ask-app", "-v", "ask_vol:/data", "alpine:3.19", "sh", "-c", "[ -e /data/v ] || echo v1 > /data/v; sleep infinity")
    wait("ask-app writes", lambda: dind("exec", "ask-app", "cat", "/data/v") == "v1")
    arc = back_up("ask-app")
    dind("exec", "ask-app", "sh", "-c", "echo v2 > /data/v; echo mine > /data/own")
    dind("stop", "-t", "0", "ask-app")
    look = lambda: sh_in("ask_vol", "cat /data/v; ls -A /data").split()
    r = restore(arc, "compose", replace_volumes=True)
    check("a stopped container of that name stops a compose restore", r["status"] != "done" and "ask-app" in str(r) and look() == ["v2", "own", "v"], (r, look()))
    check("and it is still there", dind("inspect", "-f", "{{.State.Status}}", "ask-app") == "exited")
    dind("rm", "-f", "ask-app")
    r = restore(arc, "compose")
    check("a compose restore does not replace what a volume holds unasked", r["status"] != "done" and "replace_volumes" in str(r) and look() == ["v2", "own", "v"], (r, look()))
    r = restore(arc, "compose", replace_volumes=True)
    check("it does when that is allowed", r["status"] == "done" and look() == ["v1", "v"], (r, look()))
    dind("volume", "rm", "ask_vol")
    r = restore(arc, "compose")
    check("and needs no consent for a new volume", r["status"] == "done" and look() == ["v1", "v"], (r, look()))

    # A folder that was left out holds a name that is not valid UTF-8.
    odd = "$(printf 'caf\\351')"
    dind("run", "-d", "--init", "--name", "odd-app", "-v", "odd_vol:/data", "alpine:3.19", "sleep", "infinity")
    dind("exec", "odd-app", "sh", "-c", f"echo v1 > /data/v; mkdir /data/cache; echo keep > /data/cache/{odd}")
    api("POST", "/api/container-settings", {"target": "container:odd-app", "leave_out": ["cache/"]})
    arc = back_up("odd-app")
    dind("exec", "odd-app", "sh", "-c", "echo v2 > /data/v")
    dind("rm", "-f", "odd-app")
    r = restore(arc, "direct")
    left = sh_in("odd_vol", f"cat /data/v /data/cache/{odd}; ls -A /data").split()
    check("a folder that was left out comes back whole, odd names and all", r["status"] == "done" and left == ["v1", "keep", "cache", "v"], (r, left))
    dind("rm", "-f", "odd-app")

    # The same name in a folder that is backed up cannot be stored, so the backup is not complete.
    dind("run", "-d", "--init", "--name", "gap-app", "-v", "gap_vol:/data", "alpine:3.19", "sleep", "infinity")
    dind("exec", "gap-app", "sh", "-c", f"echo v1 > /data/v; mkdir /data/sub; echo only-here > /data/sub/{odd}")
    arc = back_up("gap-app")
    dind("rm", "-f", "gap-app")
    look = lambda: sh_in("gap_vol", f"cat /data/v /data/sub/{odd} 2>/dev/null; true").split()
    r = restore(arc, "direct")
    check("an incomplete backup does not replace what it misses", r["status"] != "done" and "allow_incomplete" in str(r) and look() == ["v1", "only-here"], (r, look()))
    r = restore(arc, "direct", allow_incomplete=True)
    check("unless that is allowed", r["status"] == "done" and look() == ["v1"], (r, look()))
    dind("rm", "-f", "gap-app")

    # A folder that cannot hold both of two names, as those of Windows
    fat = on_host("sh", "-c", "dd if=/dev/zero of=/fat.img bs=1M count=16 2>/dev/null && mkfs.vfat /fat.img >/dev/null && mkdir -p /srv/fat && mount -o loop,shortname=mixed /fat.img /srv/fat && echo mounted", check=False)
    if fat != "mounted":
        print("  skip  no FAT here to try names that differ only in case", flush=True)
        return
    dind("run", "-d", "--init", "--name", "case-app", "-v", "/srv/both:/data", "alpine:3.19", "sleep", "infinity")
    dind("exec", "case-app", "sh", "-c", "echo upper > /data/Makefile; echo lower > /data/makefile")
    arc = back_up("case-app")
    dind("rm", "-f", "case-app")
    r = restore(arc, "direct", bind_path_overrides=[{"source_path": "/srv/both", "target_host_path": "/srv/fat/app"}])
    check("two files whose names differ only in case do not become one", r["status"] != "done" and "upper and lower case" in str(r), r)
    on_host("umount", "/srv/fat", check=False)


def chaos_hostile_filesystem(secret_key):
    print("\n== Chaos 3: Hostile Filesystem Torture (Plain + Encrypted) ==", flush=True)
    dind("run", "-d", "--name", "nasty-fs", "-v", "nasty_vol:/data", "alpine:3.19", "sleep", "infinity")
    long_dir = "/data/" + "/".join([f"d{i:02d}_0123456789abcdef" for i in range(12)])  # >240 chars PAX path
    setup_script = f"""set -e
mkdir -p /data/sub "{long_dir}"
printf 'utf8-ok' > '/data/naïve 🚀 "quote".txt'
printf 'back-ok' > '/data/back\\slash.txt'
printf 'nl-ok' > "$(printf '/data/line\\nbreak.txt')"
printf 'deep-ok' > "{long_dir}/very_long_target_filename_for_pax_test.txt"
: > /data/empty.bin
chmod 0640 /data/empty.bin
printf 'hardlink-content' > /data/hard-a.txt
ln /data/hard-a.txt /data/hard-b.txt
printf 'rel-target' > /data/sub/ok.txt
ln -s sub/ok.txt /data/rel-link
ln -s does-not-exist/nowhere /data/dangling-link
ln -s /etc/passwd /data/escape-link
mkfifo /data/my-fifo
"""
    dind("exec", "-i", "nasty-fs", "sh", inp=setup_script.encode())

    archives = {}
    for label, env in [("plain", {}), ("encrypted", {"DDD_ENCRYPTION_KEY": secret_key})]:
        start_ddd(env)
        st, j = api("POST", "/api/backup/container", {"container": "nasty-fs", "scope": "full"})
        res = wait_job(j["job_id"], secs=90)
        check(f"{label} backup of hostile filesystem succeeded", res.get("status") == "done", res)
        arc = res["archive_name"]
        archives[label] = arc

        # Verify via inspect
        _, ins = api("GET", f"/api/backups/{urllib.parse.quote(arc)}/inspect")
        check(f"{label} hostile archive passes SHA-256 inspect", ins.get("ok") and ins.get("scan", {}).get("ok"), ins)

        # Restore into sandbox clone and verify every edge case
        clone = f"nasty-clone-{label}"
        _, rj = api("POST", "/api/restore/execute", {"archive_filename": arc, "mode": "sandbox", "target_name": clone})
        rres = wait_job(rj["job_id"], secs=90)
        check(f"{label} sandbox restore of hostile filesystem succeeded", rres.get("status") == "done", rres)

        verify_script = f"""set -e
[ "$(cat '/data/naïve 🚀 "quote".txt')" = "utf8-ok" ]
[ "$(cat '/data/back\\slash.txt')" = "back-ok" ]
[ "$(cat "$(printf '/data/line\\nbreak.txt')")" = "nl-ok" ]
[ "$(cat "{long_dir}/very_long_target_filename_for_pax_test.txt")" = "deep-ok" ]
[ -f /data/empty.bin ] && [ "$(wc -c < /data/empty.bin)" -eq 0 ]
[ "$(cat /data/hard-a.txt)" = "hardlink-content" ] && [ "$(cat /data/hard-b.txt)" = "hardlink-content" ]
[ "$(readlink /data/rel-link)" = "sub/ok.txt" ]
[ "$(readlink /data/dangling-link)" = "does-not-exist/nowhere" ]
[ "$(readlink /data/escape-link)" = "/etc/passwd" ]
[ ! -e /data/my-fifo ]  # holds no data, so it is left out on purpose; reading it would hang the backup
echo ALL_OK
"""
        out = dind("exec", "-i", clone, "sh", inp=verify_script.encode(), check=False)
        check(f"{label} restored all UTF-8/newline/PAX/empty/hardlink/symlink edge cases intact", out.strip() == "ALL_OK", out)
        # Clean up clone via sandbox API
        sid = json.loads(rres["result_json"]).get("sandbox_id", "")
        if sid:
            api("POST", "/api/sandbox/remove", {"sandbox_id": sid})

    return archives


def chaos_bitflip_fuzz(archives, secret_key):
    print("\n== Chaos 4: Random-Offset Bit-Flip Fuzzing (Plain + Encrypted) ==", flush=True)
    start_ddd({"DDD_ENCRYPTION_KEY": secret_key})
    rng = random.Random(42)

    for label, arc in archives.items():
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/backups/{urllib.parse.quote(arc)}/download", timeout=30) as r:
            orig = r.read()
        n = len(orig)
        # 10 offsets across header (magic/method/flags), early, middle, late, and final CRC/trailer/MAC
        # (Skip RFC 1952 gzip MTIME header bytes 4..7 on plain .tar.gz, which gzip does not CRC.)
        offsets = [0, 2, 3, 25, n // 8, n // 4, n // 2, (3 * n) // 4, max(0, n - 40), max(0, n - 8), n - 1]
        if label == "encrypted":
            offsets = [0, 5, 25, n // 8, n // 4, n // 2, (3 * n) // 4, max(0, n - 40), max(0, n - 12), n - 1]
        # Deduplicate while preserving spread
        offsets = sorted(set(o for o in offsets if 0 <= o < n))
        ext = ".tar.gz.age" if arc.endswith(".tar.gz.age") else ".tar.gz"
        failures = []
        for idx, off in enumerate(offsets):
            corrupt = bytearray(orig)
            corrupt[off] ^= (1 << (rng.randint(0, 7)))
            fname = f"fuzz-{label}-{idx}_1750000{idx:03d}{ext}"
            up_st, up_r = api("POST", f"/api/backups/upload?filename={fname}", raw=bytes(corrupt))
            if up_st != 200 or not up_r.get("ok"):
                failures.append(f"upload@{off}: {up_st} {up_r}")
                continue
            _, ins = api("GET", f"/api/backups/{urllib.parse.quote(fname)}/inspect")
            scan_ok = ins.get("scan", {}).get("ok")
            if scan_ok is not False:
                failures.append(f"inspect@{off}/{n} falsely passed: {ins}")
            # Also confirm restore refuses it
            rst, rj = api("POST", "/api/restore/execute", {"archive_filename": fname, "mode": "sandbox", "target_name": f"fuzz-bad-{idx}"})
            if rst in (200, 202) and rj.get("job_id"):
                done = wait_job(rj["job_id"], secs=30)
                if done.get("status") != "failed":
                    failures.append(f"restore@{off}/{n} did not fail: {done}")
            api("DELETE", f"/api/backups/{urllib.parse.quote(fname)}")
        check(f"{label} bit-flip fuzzing rejected all {len(offsets)}/{len(offsets)} corrupted offsets without crash",
              not failures and api("GET", "/api/health")[1].get("ok"), failures)


def on_backups(script):
    return dind("run", "--rm", "-v", "ddd_backups:/b", "alpine:3.19", "sh", "-c", script)


def all_done():
    """No job runs, and no worker that has outlived DDD: both would still write what they had begun."""
    return not dind("ps", "-q", "-f", "name=ddd-worker-") and not [j for j in api("GET", "/api/jobs")[1].get("jobs", []) if j.get("status") in ("queued", "running")]


def chaos_drive_goes_away():
    print("\n== Chaos 5: The Backup Drive Goes Away ==", flush=True)
    start_ddd()
    marker = "/b/.ddd-mount-ok"
    everything = f"cd /b && find . -type f ! -name .ddd-mount-ok -exec md5sum {{}} + | sort; find . -type d | sort"
    tool = lambda name, args={}: api("POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
    jobs = lambda: [s["name"] for s in api("GET", "/api/schedules")[1]["schedules"]]
    api("POST", "/api/schedules", {"id": "", "name": "KeepMe", "target_kind": "container", "target_name": "pause-victim", "schedule": "24h", "keep_last": 5})
    had = jobs()
    wait("all is done", all_done)
    check("there is a job to lose", "KeepMe" in had, had)

    # While DDD runs. A file that is missing looks the same as a drive that is.
    on_backups(f"rm {marker}")
    before = on_backups(everything)
    tool("ddd_list_schedules")
    tool("ddd_health")
    api("POST", "/api/mount-sizes?target=container:pause-victim&refresh=1")
    refused = api("POST", "/api/backup/container", {"container": "pause-victim"})[0]
    check("without the drive a backup is refused", refused == 503, refused)
    check("the jobs stay in memory", jobs() == had, jobs())
    check("without the drive nothing is written", on_backups(everything) == before)
    on_backups(f"touch {marker}")
    tool("ddd_list_schedules")
    saved = [s["name"] for s in json.loads(read_meta_file("schedules.json"))]
    check("with the drive back all jobs are still saved", sorted(saved) == sorted(had), saved)

    # DDD is killed during a pause, and starts again before the drive is there
    api("POST", "/api/backup/container", {"container": "pause-victim", "scope": "full", "quiesce": "pause"})
    seen = kill_ddd_during_pause()
    check("ddd was killed during a pause again", seen == "paused=true", seen)
    wait("the worker is done", lambda: not dind("ps", "-q", "-f", "name=ddd-worker-"), 120)
    on_backups(f"rm {marker}")
    before = on_backups(everything)
    dind("start", "ddd")
    wait("ddd healthy", lambda: api("GET", "/api/health")[1].get("ok"))
    tool("ddd_list_schedules")
    time.sleep(2)
    check("a start without the drive writes nothing", on_backups(everything) == before)
    on_backups(f"touch {marker}")
    api("GET", "/api/containers")
    check("the jobs are back with the drive", sorted(jobs()) == sorted(had), jobs())
    check("the paused container runs again with the drive", dind("inspect", "-f", "{{.State.Paused}}", "pause-victim") == "false")
    left = [f for f in list_backup_files() if ".tmp" in f or f.startswith(".staging")]
    check("what was cut off is cleaned up with the drive", not left, left)


def when_stopped(name, then):
    """Run a script inside the host as soon as a backup has stopped a container. Its worker holds still meanwhile."""
    return on_host("sh", "-c", f"""
n=0
while [ $n -lt 1500 ]; do
  if [ "$(docker inspect -f '{{{{.State.Status}}}}' {name})" = exited ]; then
    pkill -STOP -f '[d]dd worker backup'
    {then}
    pkill -CONT -f '[d]dd worker backup'
    echo hit; exit 0
  fi
  n=$((n+1)); sleep 0.02
done
echo never
""", check=False)


def chaos_container_lifecycle():
    print("\n== Chaos 7: Containers That Do Not Come Back, Overlapping Backups and Secrets in Logs ==", flush=True)
    start_ddd()
    status = lambda name: dind("inspect", "-f", "{{.State.Status}}", name, check=False)
    inside = lambda name, text: dind("exec", name, "sh", "-c", text, check=False)
    fill = "dd if=/dev/urandom of=/data/big bs=1M count=500 2>/dev/null"
    markers = lambda: on_backups("ls -A /b/.ddd/resume /b/.ddd/hooks 2>/dev/null | grep -v : | grep . || true")

    # The port of a stopped container is taken before the backup can start it again.
    dind("run", "-d", "--init", "--name", "life-app", "-p", "8099:80", "-v", "life_vol:/data", "alpine:3.19", "sh", "-c", "echo up >> /data/starts; sleep infinity")
    inside("life-app", fill)
    api("POST", "/api/container-settings", {"target": "container:life-app", "post_exec": "echo after >> /data/hook"})
    _, sch = api("POST", "/api/schedules", {"id": "", "name": "Life", "target_kind": "container", "target_name": "life-app", "schedule": "24h", "quiesce_mode": "stop", "retries": 0})
    sid = sch["schedule"]["id"]
    _, run = api("POST", f"/api/schedules/{sid}/run")
    hit = when_stopped("life-app", "docker run -d --name life-thief -p 8099:80 alpine:3.19 sleep infinity >/dev/null")
    job = wait_job(run["job_id"], 120)
    item = [s for s in api("GET", "/api/schedules")[1]["schedules"] if s["id"] == sid][0]
    check("a container that cannot be resumed makes the job incomplete", hit == "hit" and item["last_status"] == "partial" and "could not be resumed" in item["last_error"], (hit, item, job))
    check("health tells of it", not api("GET", "/api/health")[1].get("backups_ok", True) or api("GET", "/api/health")[1].get("problems"), api("GET", "/api/health")[1])
    check("DDD remembers the container and its command", status("life-app") == "exited" and len(markers().split()) == 2, (status("life-app"), markers()))
    dind("rm", "-f", "life-thief")
    wait("DDD resumes life-app by itself", lambda: status("life-app") == "running", 90)
    wait("the command it still owed", lambda: inside("life-app", "cat /data/hook") == "after", 90)
    wait("nothing is owed any more", lambda: not markers(), 30)
    check("a container comes back as soon as Docker can start it, and its command runs once", True)
    api("DELETE", f"/api/schedules/{sid}")
    api("POST", "/api/container-settings", {"target": "container:life-app", "post_exec": ""})

    # Two backups of one container at once: each of them stops it, and none sees the work of the other.
    before = len(inside("life-app", "cat /data/starts").split())
    ids = [api("POST", "/api/backup/container", {"container": "life-app", "quiesce": "stop"})[1]["job_id"] for _ in range(2)]
    done = [wait_job(i, 180) for i in ids]
    after = len(inside("life-app", "cat /data/starts").split())
    check("overlapping backups take turns", [d.get("status") for d in done] == ["done", "done"] and after == before + 2 and status("life-app") == "running", (done, before, after))

    # Who waits for the answer has a job as well, so `docker stop` lets go of the container.
    asker = threading.Thread(target=lambda: _quietly(lambda: api("POST", "/api/backup/container?sync=1", {"container": "life-app", "quiesce": "stop"})))
    asker.start()
    wait("the backup to stop life-app", lambda: status("life-app") == "exited", 30)
    listed = [j["status"] for j in api("GET", "/api/jobs")[1]["jobs"] if j["target"] == "life-app"]
    dind("stop", "ddd")
    asker.join(30)
    check("a backup somebody waits for is a job", "running" in listed, listed)
    check("docker stop during such a backup lets the container run again", status("life-app") == "running", status("life-app"))

    # A marker that was cut off while it was written says nothing about a container that somebody has stopped.
    dind("stop", "-t", "1", "life-app")
    cid = dind("inspect", "-f", "{{.Id}}", "life-app")
    on_backups(f"mkdir -p /b/.ddd/resume; : > /b/.ddd/resume/{cid}")
    start_ddd()
    wait("the unfinished marker is gone", lambda: not markers(), 30)
    check("an unfinished marker starts nothing", status("life-app") == "exited", status("life-app"))

    # Docker deletes a container with --rm as soon as it stops.
    dind("run", "-d", "--rm", "--init", "--name", "life-rm", "-v", "life_rm:/data", "alpine:3.19", "sleep", "infinity")
    code, r = api("POST", "/api/backup/container?sync=1", {"container": "life-rm", "quiesce": "stop"})
    check("a container with --rm survives a backup that was to stop it", code == 200 and status("life-rm") == "running" and "--rm" in " ".join(r.get("warnings", [])), (code, r))

    # What a program prints when it fails
    dind("run", "-d", "--name", "life-secret", "-e", "DB_PASSWORD=hunter22xyz", "-v", "life_s:/data", "alpine:3.19", "sh", "-c", "echo refused $DB_PASSWORD at postgres://app:other77pw@db/x; exit 3")
    wait("life-secret to end", lambda: status("life-secret") == "exited", 30)
    code, r = api("POST", "/api/backup/container?sync=1", {"container": "life-secret"})
    _, j = api("POST", "/api/restore/execute", {"archive_filename": r.get("archive_name"), "mode": "sandbox", "target_name": "life-secret-copy"})
    failed = wait_job(j["job_id"], 120)
    res = json.loads(failed.get("result_json") or "{}")
    res.pop("compose_yml", None)
    res.pop("env_file", None)
    jobs_no_res = [{k: v for k, v in item.items() if k != "result_json"} for item in api("GET", "/api/jobs")[1].get("jobs", [])]
    told = json.dumps([res, api("GET", "/api/history")[1], jobs_no_res])
    check("why a restored container failed is told without its secrets", "refused ***REDACTED***" in told and "postgres://***REDACTED***@db/x" in told and "hunter22xyz" not in told and "other77pw" not in told, told)
    dind("rm", "-f", "life-app", "life-rm", "life-secret", "life-secret-copy", check=False)


def _quietly(fn):
    try:
        fn()
    except Exception:
        pass


def main():
    try:
        sh("docker", "rm", "-fv", HOST, check=False)
        sh("docker", "run", "-d", "--privileged", "--name", HOST,
           "-p", f"127.0.0.1:{PORT}:8080",
           "docker:dind", "dockerd", "--host=unix:///var/run/docker.sock")
        wait("chaos dockerd", lambda: dind("version"))
        on_host("sh", "-c", "cat > /usr/local/bin/worker_ids; chmod +x /usr/local/bin/worker_ids", inp=WORKER_IDS.encode())
        load_image(IMAGE)
        load_image("alpine:3.19")
        keygen = dind("run", "--rm", IMAGE, "keygen")
        secret_key = [l.strip() for l in keygen.splitlines() if l.startswith("AGE-SECRET-KEY-")][0]

        start_ddd()
        chaos_parallel_storm()
        chaos_sigkill_and_aborted_tcp()
        chaos_restore_cut_off()
        chaos_port_in_use()
        chaos_single_file()
        chaos_stack_together()
        chaos_stack_of_old_and_new()
        chaos_nested_undone()
        chaos_command_beside()
        chaos_guarded_restores()
        chaos_not_a_worker()
        chaos_used_since()
        chaos_answer_lost()
        archives = chaos_hostile_filesystem(secret_key)
        chaos_bitflip_fuzz(archives, secret_key)
        chaos_drive_goes_away()
        chaos_container_lifecycle()
    finally:
        sh("docker", "rm", "-fv", HOST, check=False)

    bad = [n for n, ok in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(bad)} of {len(RESULTS)} Blood Chaos checks passed")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
