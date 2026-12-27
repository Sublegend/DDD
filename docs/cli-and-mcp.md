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
docker exec ddd /ddd restore <archive>                     # sandbox clone beside the original
docker exec ddd /ddd restore <archive> --mode direct       # in-place restore under original names
docker exec ddd /ddd restore <archive> --mode direct --if-one-fails keep  # stack, one service at a time
docker exec ddd /ddd restore <archive> --file <path>       # restore a single file or folder
docker exec ddd /ddd restore <archive> --app-folder /srv/app              # relocate app folder
docker exec ddd /ddd config export > ddd-config.json       # export jobs & settings
docker exec -i ddd /ddd config import - < ddd-config.json  # import jobs & settings
docker exec ddd /ddd config import --from-offsite          # import newest config from offsite
docker exec ddd /ddd health                                # server health check (used by Docker HEALTHCHECK)
docker exec ddd /ddd llms                                  # print the guide for AI agents (same text as /llms.txt)
docker exec ddd /ddd version                               # print version
docker run --rm ghcr.io/sublegend/ddd:v0.1 keygen          # generate an age encryption key
```

### CLI Conventions

- Run `/ddd <command> --help` to list all options for a command.
- Pass `--json` for machine-readable output.
- **Exit codes:** `0` = success, `1` = runtime failure, `2` = invalid command line. Unknown or misspelled flags always fail with exit code `2` instead of being silently ignored.
- Backups, verifications, and restores triggered from the CLI appear in the Web UI job history.
- **Surviving DDD restarts:** Commands started via `docker exec ddd` stop if the `ddd` container restarts. To run a standalone command independently, launch a one-off container with the same mounts:
  ```bash
  docker run --rm \
    -v /var/run/docker.sock:/var/run/docker.sock \
    -v ddd-backups:/backups \
    ghcr.io/sublegend/ddd:v0.1 backup web
  ```

---

## REST API & Bearer Tokens

- **`DDD_API_TOKEN`** — Full-access Bearer token for REST API and `/mcp`.
- **`DDD_READONLY_TOKEN`** — Read-only Bearer token (`GET` endpoints, pre-flight checks, `/metrics`, and read-only MCP tools). Mutating calls and archive downloads return `403`, and Golden Records / Compose / `.env` payloads are withheld because they can contain secrets.
- Valid `Authorization: Bearer ...` headers bypass browser Origin/Host CSRF checks.
- **Self-describing agent docs:** `curl http://localhost:8080/llms.txt`, or `docker exec ddd /ddd llms` when the port isn't reachable. `GET /llms.txt` is public even when `DDD_PASSWORD` or a token is set: it is static documentation with no data about your containers. `/metrics`, `/mcp`, and every other API route except `/api/health` and `/api/auth/*` still require a login or token.

### Logging In with a Password

Without a Bearer token, log in with `DDD_PASSWORD` and reuse the session cookie (valid for 24 hours). Send an `Origin` header matching DDD's own address: requests that change something get `403` if their `Origin` names another host or port (CSRF protection).

```bash
curl -c cookies.txt -X POST http://localhost:8080/api/auth/login \
  -H "Origin: http://localhost:8080" \
  -H "Content-Type: application/json" \
  -d '{"password":"your-password"}'
curl -b cookies.txt http://localhost:8080/api/containers
```

`GET /api/auth/status` reports whether a login is needed, and `POST /api/auth/logout` ends the session.

### Recommended Setup Workflow

1. **Discover** — `GET /api/containers` lists stacks and containers with their mounts.
2. **Set defaults** — `POST /api/container-settings` for each stack or container (`ContainerSettings`). Media, download, and cache exclusions belong here. The call replaces the target's whole entry, so read `GET /api/container-settings` first and send back what should stay.
3. **Create jobs** — `POST /api/schedules` with targets, time, and retention. Jobs inherit the defaults from step 2.
4. **Run and verify** — `POST /api/schedules/<id>/run`, follow `GET /api/jobs/<id>`, then check `GET /api/backups/<file>/inspect`.

```bash
curl -X POST http://localhost:8080/api/container-settings \
  -H "Authorization: Bearer $DDD_API_TOKEN" -H "Content-Type: application/json" \
  -d '{"target":"stack:media","exclude":["sonarr:/tv","radarr:/movies"],"leave_out":["cache/","*.log"]}'

curl -X POST http://localhost:8080/api/schedules \
  -H "Authorization: Bearer $DDD_API_TOKEN" -H "Content-Type: application/json" \
  -d '{"name":"Nightly","target_kind":"all","schedule":"0 3 * * *","keep_last":7}'
```

- `exclude` and `leave_out` on a schedule (`ScheduleItem`) are **job-only overrides** added on top of the defaults; other jobs and manual backups don't see them.
- `POST /api/backup/*` accepts overrides for a single run. `"scope":"config_only"` skips **all** volumes and bind mounts, including `/config` — see [Settings, Jobs & One-Off Backups](backups.md#settings-jobs--one-off-backups).

### Synchronous Requests (`?wait=true`)

Trigger a backup and wait for completion (or omit `?wait=true` and poll `/api/jobs/:id`):

```bash
curl -X POST "http://localhost:8080/api/backup/container?wait=true" \
  -H "Authorization: Bearer $DDD_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"container":"mydb","scope":"full"}'
```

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

Every MCP invocation is logged to `/backups/.ddd/audit.jsonl`.

| Tier | Tools | Guardrails |
|---|---|---|
| **Read-only** | `ddd_health`, `ddd_list_containers`, `ddd_list_backups`, `ddd_inspect_backup`, `ddd_browse_backup`, `ddd_preflight_restore`, `ddd_list_schedules`, `ddd_audit_log`, `ddd_list_offsite` | Allowed with `DDD_READONLY_TOKEN` |
| **Non-destructive** | `ddd_backup_container`, `ddd_backup_stack`, `ddd_restore_sandbox`, `ddd_create_schedule`, `ddd_delete_schedule`, `ddd_fetch_offsite` | Requires full access (`DDD_API_TOKEN` or stdio) |
| **Destructive** | `ddd_restore_files`, `ddd_restore_inplace`, `ddd_delete_backup` | Requires `"confirm": true`; blocked under `DDD_READONLY_TOKEN` |

---

[← Previous: Encryption & Offsite Copies](encryption-and-offsite.md) · [All Docs](README.md) · [Next: Monitoring, Checks & Metrics →](monitoring.md)
