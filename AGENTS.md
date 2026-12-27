# AGENTS.md

DDD is a self-contained backup and disaster-recovery container for Docker written in pure **Blood (`0.0.25`)**, compiled to a single static musl binary (`/ddd`) inside a `FROM scratch` image with an embedded Web UI (zero Node build, zero CDN dependencies).

## Route & References

- **Project docs:** [README.md](README.md), [CONTRIBUTING.md](CONTRIBUTING.md), [docs/building.md](docs/building.md), [docs/known-limits.md](docs/known-limits.md), [blood/build.sh](blood/build.sh)
- **Blood language & idioms:** [anomalyco/blood](https://github.com/anomalyco/blood) — read [skills/blood/SKILL.md](https://github.com/anomalyco/blood/blob/production/skills/blood/SKILL.md) and [docs/style.md](https://github.com/anomalyco/blood/blob/production/docs/style.md) when writing or upgrading Blood code
- **Discovering symbols:** inspect `blood/src/` directly or query with `blood map` / `blood show --docs` — do not duplicate file or symbol inventories in this file

## Commands

Build on Linux ext4 (WSL2 works; `blood/build.sh` stages sources in `/tmp/blood-ddd-v01` or `DDD_BUILD_DIR`):

```bash
bash blood/build.sh check        # typecheck & ownership
bash blood/build.sh test         # unit tests (must run as non-root)
bash blood/build.sh build        # static x86_64-unknown-linux-musl -> blood/bin/amd64/ddd
bash blood/build.sh build-arm64  # static aarch64-unknown-linux-musl -> blood/bin/arm64/ddd
bash blood/build.sh all          # check + test + amd64 + arm64
```

Docker image & end-to-end DinD verification (run the relevant suite after changes):

```bash
docker build -t ddd:drill -f blood/Dockerfile blood
python blood/drill/restore_drill.py up && python blood/drill/restore_drill.py run; python blood/drill/restore_drill.py down  # backup/restore changes
python blood/drill/chaos_checks.py      # restore, pausing, crash-recovery, or cleanup changes
python blood/drill/edge_checks.py       # dumps, encryption, disk-full/unmount, ARM changes
python blood/drill/attack_checks.py     # HTTP, auth, CSRF, upload, or path-guard changes
node blood/drill/ui_e2e.mjs             # Web UI changes
```

Verify any JavaScript edit inside `blood/src/web_ui.blood` with `node --check`.

## Non-Obvious Invariants & Gotchas

- **FFI symbols:** Every C function called via FFI must also be listed in `ffi.symbols` in `blood/package.blood`, or `blood test` refuses to run.
- **Concurrency:** Always `provide { std.sys.Unix.Live }` inside spawned concurrent HTTP tasks (`std.sys.Unix` is not `shareable`).
- **Windows line endings:** Pass embedded container shell scripts through `ddd.orchestrator.script_text` so Windows CRLF checkouts do not break scripts inside Linux containers.
- **Build artifacts:** Keep `.blood/` and `blood/bin/` gitignored; never commit compiled binaries.
- **Versioning:** `blood/src/version.blood` (`VERSION`) is the single source of truth — CLI, UI, `/llms.txt`, metrics, and tests derive from it. Release builds can override it without dirtying the repo via `DDD_VERSION=X.Y.Z bash blood/build.sh all`.
- **CA bundle:** `blood/ca-certificates.crt` comes from Mozilla (`https://curl.se/docs/caextract.html`); verify its published SHA-256 when refreshing.
- **Security & data-safety boundaries:**
  - Never write archive contents into sensitive host paths (`no_go`), never follow symlinks inside live container trees (`walk_in`), and strip setuid bits on host bind restores.
  - Pre/post container hooks come from `container_settings.json` only — never from container labels.
  - Never write backups or persist state when `mount_guard` reports the backup mount is missing; never overwrite existing offsite objects.
  - Never leak secrets into `/metrics`, read-only API/MCP responses, or scrubbed Golden Records.
  - Restores are transactional up to the commit marker (never undo once old-file deletion begins); helper containers/volumes carry `ddd.owner` and restore drills carry `ddd.drill=true` so startup cleanup never touches active work.
