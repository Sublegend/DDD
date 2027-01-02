[← Back to README](../README.md) · [All Docs](README.md)

# CLI, REST API & MCP Integration

## Command Line (`/ddd`)

The same binary runs every command without needing the Web UI — useful for scripts or when the Web UI isn't reachable:

```bash
docker exec ddd /ddd list                                  # list all archives
docker exec ddd /ddd list <archive> data/volumes           # list files inside an archive
docker exec ddd /ddd backup my-app --no-secrets            # scrub passwords for sharing
docker exec ddd /ddd stack my-stack --changes              # incremental stack backup
docker exec ddd /ddd verify --all                          # verify SHA-256 of every archive
docker exec ddd /ddd download <archive> > backup.tar       # copy a backup out, with the full backup it needs (--all: with all that build on it). A full one alone keeps its own format: name it .tar.gz
docker exec ddd /ddd unpack <file>                         # take such a file apart that lies in the backup folder
docker exec ddd /ddd restore <archive>                     # sandbox clone beside the original
docker exec ddd /ddd restore <archive> --mode direct       # in-place restore under original names
docker exec ddd /ddd restore <archive> --mode direct --if-one-fails keep  # stack, one service at a time
docker exec ddd /ddd restore <archive> --mode compose      # only the data, plus a compose file to start yourself (--replace-volumes: also over volumes that hold files)
docker exec ddd /ddd restore <archive> --file <path>       # restore a single file or folder
docker exec ddd /ddd restore <archive> --app-folder /srv/app              # relocate app folder
docker exec ddd /ddd containers                            # stacks and containers, with mounts and settings
docker exec ddd /ddd containers --sizes                    # the same, with how much each mount holds
docker exec ddd /ddd settings set stack:media --skip-media # leave media mounts out of every backup
docker exec ddd /ddd schedule list                         # scheduled jobs and how they went
docker exec ddd /ddd checkup                               # what is wrong, and what is still to set up (exit code 1: something is wrong)
docker exec ddd /ddd alerts set --url https://ntfy.sh/<topic>  # who hears of a failed backup; then `alerts test`
docker exec ddd /ddd drill run stack:my-stack              # test whether its newest backup can be restored
docker exec ddd /ddd drill set --days 30                   # do that by itself with everything, every 30 days
docker exec ddd /ddd config export > ddd-config.json       # export jobs & settings
docker exec -i ddd /ddd config import - < ddd-config.json  # import jobs & settings
docker exec ddd /ddd config import --from-offsite          # import newest config from offsite
docker exec ddd /ddd password                              # is the password of the web page chosen? `password reset` forgets it
docker exec ddd /ddd health                                # server health check (used by Docker HEALTHCHECK)
docker exec ddd /ddd llms                                  # print the guide for AI agents (same text as /llms.txt)
docker exec ddd /ddd version                               # print version
docker run --rm ghcr.io/sublegend/ddd:v0.1 keygen          # generate an age encryption key
```

### Set Up from the Command Line

The recommended first-day path for local scripts and AI agents. `docker exec` needs no password or token.

```bash
# 1. Discover: [media], [cache] and [network] mark mounts worth a look, --sizes shows other large ones
docker exec ddd /ddd containers --sizes

# 2. Set the defaults that every backup of a stack or container follows
docker exec ddd /ddd settings set stack:media --skip-media --leave-out cache/
docker exec ddd /ddd settings set container:web --exclude /cache --quiesce stop

# 3. Schedule
docker exec ddd /ddd schedule add --name Nightly --cron "0 3 * * *" --all --keep 7 --keep-weekly 4

# 4. Run it now and wait for the result
docker exec ddd /ddd schedule list
docker exec ddd /ddd schedule run <id>
```

| Command | What it does |
|---|---|
| `ddd containers [<target>] [--sizes]` | Lists stacks and containers, or only `stack:<name>` / `container:<name>`, with state, detected database, mounts, and saved settings. `--sizes` measures each volume and folder (read-only); `>=` means counting stopped at a limit. With `--json`: `mount_sizes` and `mount_size_errors` |
| `ddd settings [get] [<target>]` | Shows all saved settings, or those of `stack:<name>` / `container:<name>` |
| `ddd settings set <target> ...` | Changes only what it names: `--skip-media`, `--skip-caches`, `--keep-media`, `--exclude`, `--include`, `--leave-out`, `--clear-leave-out`, `--quiesce`, `--image` |
| `ddd settings reset <target>` | Forgets the settings of a target |
| `ddd schedule list` | Lists jobs with their id, targets, time, retention, and last result |
| `ddd schedule add` / `set` | Creates a job; with `--id` of an existing one, changes only what it names. No two jobs can have the same `--name` |
| `ddd schedule rm <id>` | Deletes a job. Its backups stay |
| `ddd schedule run <id>` | Runs a job now and waits for the result; `--no-wait` only starts it |

- A running DDD takes job changes over within seconds, and the Web UI shows them. Without a running DDD the commands write to the backup folder after 10 seconds, and `schedule run` does the backup itself.
- `schedule add` has no `--exclude`: exclusions belong in `ddd settings`, so manual backups follow them too.
- Hook commands and monitor addresses can hold secrets and are shown as `********`. `ddd config export --secrets` includes them.
- **Git Bash on Windows** rewrites `/ddd` and `/path` into Windows paths. Put `MSYS_NO_PATHCONV=1` before the command, or use PowerShell.

### CLI Conventions

- Run `/ddd <command> --help` to list all options for a command.
- Pass `--json` for machine-readable output.
- `--data-dir`, `--staging-dir`, and `--backup-dir` override the [detected folders](getting-started.md#storage-layout) for one command. `--backup-dir` alone uses that folder for everything.
- **Exit codes:** `0` = success, `1` = runtime failure, `2` = invalid command line. Unknown or misspelled flags always fail with exit code `2` instead of being silently ignored.
- Backups, verifications, and restores triggered from the CLI appear in the Web UI job history.
- **Surviving DDD restarts:** Commands started via `docker exec ddd` stop if the `ddd` container restarts. To run a standalone command independently, launch a one-off container with the same mounts:
  ```bash
  docker run --rm \
    -v /var/run/docker.sock:/var/run/docker.sock \
    -v ddd-data:/data \
    ghcr.io/sublegend/ddd:v0.1 backup web
  ```

---

## REST API & Bearer Tokens

- **`DDD_API_TOKEN`** — Full-access Bearer token for REST API and `/mcp`.
- **`DDD_READONLY_TOKEN`** — Read-only Bearer token (`GET` endpoints, pre-flight checks, `/metrics`, and read-only MCP tools). Mutating calls and archive downloads return `403`, and Golden Records / Compose / `.env` payloads are withheld because they can contain secrets.
- Valid `Authorization: Bearer ...` headers bypass browser Origin/Host CSRF checks.
- **Self-describing agent docs:** `curl http://localhost:8080/llms.txt`, or `docker exec ddd /ddd llms` when the port isn't reachable. `GET /llms.txt` is public: it is static documentation with no data about your containers. `/metrics`, `/mcp`, and every other API route except `/api/health` and `/api/auth/*` still require a login or token.

### Logging In with a Password

Without a Bearer token, log in with the password of the web page and reuse the session cookie (valid for 24 hours). Send an `Origin` header matching DDD's own address: requests that change something get `403` if their `Origin` names another host or port (CSRF protection).

```bash
curl -c cookies.txt -X POST http://localhost:8080/api/auth/login \
  -H "Origin: http://localhost:8080" \
  -H "Content-Type: application/json" \
  -d '{"password":"your-password"}'
curl -b cookies.txt http://localhost:8080/api/containers
```

`GET /api/auth/status` reports whether a login is needed, or whether somebody still has to choose a password (`setup_needed`). `POST /api/auth/password` chooses the first one, or another one together with the `current` one, and `POST /api/auth/logout` ends the session.

### Recommended Setup Workflow

1. **Discover** — `GET /api/containers` lists stacks and containers with their mounts. `looks_like_media: true` in `mount_details` marks a mount whose container path looks like media or downloads (`/movies`, `/data/tv`, `/downloads`; never below a `config` folder). It is a hint only: nothing is left out until the settings say so.
2. **Set defaults** — `POST /api/container-settings` for each stack or container (`ContainerSettings`). Media, download, and cache exclusions belong here. The call replaces the target's whole entry, so read `GET /api/container-settings` first and send back what should stay.
3. **Create jobs** — `POST /api/schedules` with targets, time, and retention. Jobs inherit the defaults from step 2.
4. **Run and verify** — `POST /api/schedules/<id>/run?wait=true`, or without `?wait=true` and follow `GET /api/jobs/<id>`. Then check `GET /api/backups/<file>/inspect`, which reads the whole archive (`?check=false` only shows what is in it and how its last check went).

```bash
curl -X POST http://localhost:8080/api/container-settings \
  -H "Authorization: Bearer $DDD_API_TOKEN" -H "Content-Type: application/json" \
  -d '{"target":"stack:media","exclude":["sonarr:/tv","radarr:/movies"],"leave_out":["cache/","*.log"]}'

curl -X POST http://localhost:8080/api/schedules \
  -H "Authorization: Bearer $DDD_API_TOKEN" -H "Content-Type: application/json" \
  -d '{"name":"Nightly","target_kind":"all","schedule":"0 3 * * *","keep_last":7}'
```

- `name` on a schedule is optional, and no two jobs can have the same one (case does not matter). A taken name is answered with `409` and an `error` that says which job has it. `ddd config import` still loads a file with shared names and lists them in `notes`.
- `exclude` and `leave_out` on a schedule (`ScheduleItem`) are **job-only overrides** added on top of the defaults; other jobs and manual backups don't see them. The response's `warning` says so when they are set.
- `POST /api/backup/*` accepts overrides for a single run. `"scope":"config_only"` skips **all** volumes and bind mounts, including `/config` — see [Settings, Jobs & One-Off Backups](backups.md#settings-jobs--one-off-backups).

### Synchronous Requests (`?wait=true`)

Trigger a backup and wait for completion (or omit `?wait=true` and poll `/api/jobs/:id`):

```bash
curl -X POST "http://localhost:8080/api/backup/container?wait=true" \
  -H "Authorization: Bearer $DDD_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"container":"mydb","scope":"full"}'

curl -X POST "http://localhost:8080/api/schedules/<id>/run?wait=true" \
  -H "Authorization: Bearer $DDD_API_TOKEN"
```

A scheduled job answers `200` with `{ok, job_id, job}` when it is done, `500` with `error` when it failed, was cancelled, or is incomplete, `409` when it is already waiting or running, and `503` when DDD stops first. Without `?wait=true` it answers `202` with the `job_id` at once.

### Storage

- `GET /api/health` (also `GET /api/status`) shows, to those who are logged in, `data_dir`, `staging_dir`, `backup_dir`, and `offsite_dir` with their `…_mount_source`, `…_ok`, and `…_problem`, the free space per disk (`disks`; `free_bytes` is `null` when DDD cannot find out, and `drive` names the Windows drive that holds Docker's disk), and `leftovers` (`count`, `bytes`): archives still under `/data` although `/backups` has a mount of its own.
- `POST /api/storage/move-leftovers` moves those as a background job and answers with its `job_id`. Each archive is copied, flushed, and only then removed from its old place.
- `GET /api/backups` answers from a list kept for up to a minute; `?refresh=1` reads the folder again.

---

## Built-In MCP Server (JSON-RPC 2.0)

DDD includes a native **Model Context Protocol (MCP)** server inside the same `FROM scratch` binary — no sidecar or Node bridge required.

### Streamable HTTP (`POST /mcp`)

Point any HTTP-capable MCP client at `http://localhost:8080/mcp` with header `Authorization: Bearer $DDD_API_TOKEN` (or `$DDD_READONLY_TOKEN` for read-only access).

### Stdio (`/ddd mcp`)

```json
{
  "mcpServers": {
    "ddd": {
      "command": "docker",
      "args": ["exec", "-i", "ddd", "/ddd", "mcp"]
    }
  }
}
```

### Tool Safety Tiers

Every MCP invocation is logged to `/data/.ddd/audit.jsonl` (in the backup folder when `/data` is not mounted).

| Tier | Tools | Guardrails |
|---|---|---|
| **Read-only** | `ddd_health`, `ddd_list_containers`, `ddd_list_backups`, `ddd_inspect_backup`, `ddd_browse_backup`, `ddd_preflight_restore`, `ddd_list_schedules`, `ddd_get_container_settings`, `ddd_checkup`, `ddd_get_alerts_and_drills`, `ddd_audit_log`, `ddd_list_offsite` | Allowed with `DDD_READONLY_TOKEN` |
| **Non-destructive** | `ddd_backup_container`, `ddd_backup_stack`, `ddd_restore_sandbox`, `ddd_set_container_settings`, `ddd_create_schedule`, `ddd_run_schedule`, `ddd_delete_schedule`, `ddd_set_alerts_and_drills`, `ddd_run_drill`, `ddd_fetch_offsite` | Requires full access (`DDD_API_TOKEN` or stdio) |
| **Destructive** | `ddd_restore_files`, `ddd_restore_inplace`, `ddd_delete_backup` | Requires `"confirm": true`; blocked under `DDD_READONLY_TOKEN` |

Setting up backups over MCP takes the same steps as [the command line](#set-up-from-the-command-line):

| Tool | What it does |
|---|---|
| `ddd_get_container_settings` | Shows all saved backup settings, or those of one `target` (`stack:<name>` / `container:<name>`). A read-only token sees `********` in place of hook commands |
| `ddd_set_container_settings` | Changes only the settings it names: `exclude`, `leave_out`, `quiesce_mode`, `include_image`, `media_ok`, and hooks. `skip_caches: true` does the same for caches as `skip_media: true`, which finds the media and download mounts and leaves them out; `reset: true` forgets everything saved for the target |
| `ddd_run_schedule` | Runs a job by its `id` and answers when it is over, with the result. Set your client's timeout to the length of the backup |
| `ddd_checkup` | Lists what is wrong with the backups and what is still open after setting DDD up, each with the command that helps |
| `ddd_get_alerts_and_drills` | Shows whether anybody gets a message when a backup fails, how often restores are tested, and how the last tests went. The address of the messages can hold a token, so only its server is named |
| `ddd_set_alerts_and_drills` | Changes only what it names: `notify_url`, `notify_auth`, `notify_on`, `drill_every_days`, `drill_skip`, `drill_internet`. `send_test: true` sends a test message |
| `ddd_run_drill` | Tests whether an archive, or the newest backup of a `target`, can be restored, and answers with the result. The copy is removed again |

- `exclude` and `leave_out` replace the saved list; `[]` empties it. Exclusions belong here, not in `ddd_create_schedule`, where they count for that one job only.
- `pre_exec` and `post_exec` run commands inside the container, so changing them requires `"confirm": true`. Calls that don't name them keep them.
- With a running DDD, `ddd_run_schedule` goes through its queue over HTTP and stdio alike, so the Web UI shows the progress. Without one, the stdio server runs the job itself after 10 seconds.

---

[← Previous: Encryption & Offsite Copies](encryption-and-offsite.md) · [All Docs](README.md) · [Next: Monitoring, Checks & Metrics →](monitoring.md)
