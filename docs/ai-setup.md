[← Back to README](../README.md) · [All Docs](README.md)

# Setup Guide for AI Agents

*(For people: give your AI the link to this repository and say "Help me set this up". This page tells it how. The same text is in `/llms.txt` once DDD runs, followed by the full command and API reference.)*

## Setting DDD Up for Someone

Use this when somebody asks for something like "help me set this up". You can find out or decide most of it yourself. Ask only three questions.

### 1. Look First
Change nothing yet, and do not ask what you can see:
- The system, its time zone, whether port 8080 is free, and where the other Compose files are, so that DDD gets a folder next to them. If DDD already runs, go on with that one.
- The running stacks, their mounts, and which volumes are network shares. Never run a plain `docker volume inspect`: its `Options.o` field prints CIFS/NFS passwords in clear text. Inspect only name, type and device: `docker volume inspect --format '{{.Name}}{{with .Options}} {{index . "type"}} {{index . "device"}}{{end}}' <volume>`.
- Other drives and network shares that could hold the backups, and their free space.

### 2. Ask Three Questions
Give each one a recommendation that fits what you found, and skip what the user has already answered.
1. **Where should backups go?** Recommend a NAS or another drive if there is one. Backups on the same disk are lost with that disk.
2. **Should they be encrypted?** They contain the passwords of the apps. Recommend it when they leave this computer. Without the key, nobody can open them, so the user has to keep a copy of it somewhere else.
3. **Do you want them to run automatically?** Recommend every night, with the newest 7 kept. If the user updates on a fixed day, offer a second job just before it.

One decision per question. When an answer leaves something open, ask about that part instead of filling it in. Everything else you decide yourself and report at the end.

### 3. Passwords and Logins
- Never make up a password that the user will have to type. The one for the web page is chosen there, at the first visit: ask the user to do that, and do not do it for them. Let the user enter any other, such as the login of a NAS: in a secure prompt if your tool has one, otherwise in `.env`, in single quotes. Wire `.env` values into `docker-compose.yml` with `${...}` (such as `${DDD_ENCRYPTION_KEY}`, `${NAS_USER}`, `${NAS_PASSWORD}`, as in the template).
- Never take a login from the files of another app without asking, not even for the same NAS.
- Never show a password or key in the chat. `docker run --rm ghcr.io/sublegend/ddd:v0.1 keygen` prints two lines (`# public key: ...`, then `AGE-SECRET-KEY-1...`): write only the `AGE-SECRET-KEY-...` line straight into `.env` as `DDD_ENCRYPTION_KEY` without printing it (e.g. filter for `^AGE-SECRET-KEY-` before appending), and ask the user to copy it into a password manager.

### 4. Set It Up
1. Start from `https://raw.githubusercontent.com/Sublegend/DDD/main/blood/docker-compose.yml` (drop its `build:` block when copying outside the repo). Set `TZ`, and keep `ddd-data:/data` on a local disk.
2. **Web page:** keep `127.0.0.1:8080:8080` until a password is set. As soon as DDD runs, ask the user to open the page and choose a password (`docker exec ddd /ddd password` tells whether that is done), then switch to `8080:8080` if they want to reach it from their home network. On a headless host or a server that the internet can reach, have the user set `DDD_PASSWORD` in `.env` before the first start (and keep `127.0.0.1:8080:8080` on an internet-reachable server). You need no password for `docker exec`, so go on meanwhile. If the page asks for no password, this DDD is older: then let the user set `DDD_PASSWORD` in `.env`.
3. **NAS:** mount it at `/backups` as a named CIFS or NFS volume, as at the end of the template, with `DDD_REQUIRE_MOUNT_MARKER: "1"`. A mapped drive letter does not work with Docker Desktop, and the target folder on the NAS must already exist. DDD places `.ddd-mount-ok` itself on Docker volumes and network mounts, and Docker will not start DDD while the share cannot be reached. Docker caches a named volume's options: changing the NAS address or login requires removing the DDD container and the volume (`docker volume rm`) first; files on the NAS stay untouched.
4. **Another drive as a folder:** set `DDD_REQUIRE_MOUNT_MARKER: "1"`, so that a missing drive is not taken for an empty folder. DDD also marks the top folder of a drive itself; for a subfolder, if `docker logs ddd` asks for `.ddd-mount-ok`, check that the drive is there and create that file in the folder. DDD goes on without a restart.
5. **What to leave out:** `docker exec ddd /ddd containers --sizes` (bare `ddd ...` below is shorthand for `docker exec ddd /ddd ...`) marks `[media]`, `[cache]` and `[network]` and shows what is large. Then use `ddd settings set` with `--skip-media`, `--skip-caches` or `--exclude <mount>`. The marks for media and caches go by the path alone, so look at every other large mount too. Ask before you leave out anything that cannot be replaced, such as a photo library.
6. **Jobs:** `ddd schedule add` with `--all`, so that apps added later are included. For "last night, and one from before the updates" make two jobs with `--keep 1` each. `--keep 1 --keep-weekly 1` in one job keeps a single backup, as the newest is also the newest of its week.

### 5. Check and Hand Over
1. Run the job once with `ddd schedule run <id>`, then `ddd verify --all`. A container that was paused for its backup can show as `unhealthy` until its next health check. With a `FailingStreak` of 0, nothing failed.
2. Offer to test a restore: `ddd drill run stack:<name>` starts a copy of an app beside the original, without its ports and without internet, tells whether it runs, and removes it again. Take a small app.
3. Run `ddd checkup`. It lists what is wrong and what is still open, with the command that helps. Settle its problems and what is still to do, or ask about it.
4. Tell the user, in a few lines:
   - the address of the web page, whether its password is chosen, and where the key is
   - what is backed up, when, and how many backups are kept
   - what is left out. Name what cannot be replaced, such as photos: DDD does not protect it
   - whether a restore was tested
   - that nobody hears of a failed backup yet, and that you can help to set up alerts (`ddd alerts set --url <address>`, then `ddd alerts test`)

In Git Bash on Windows, prefix `docker exec` commands with `MSYS_NO_PATHCONV=1` so `/ddd` and container paths are not rewritten. In Windows PowerShell 5.1, leave out `2>&1` after `docker`: it shows ordinary messages in red, as if they were errors.
