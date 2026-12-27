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
- **Self-describing agent docs:** `curl http://localhost:8080/llms.txt`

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
