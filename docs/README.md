[← Back to README](../README.md)

# DDD Documentation

> [!WARNING]
> **Blood Pre-Alpha Notice:** DDD `v0.1` is written in pure [Blood](https://github.com/anomalyco/blood) (`0.0.28`), an **early pre-alpha** compiler and runtime that is **not yet certified or production-hardened**. Its cryptography and outbound `https://` (`tls`) package are unaudited (TLS 1.3 only). Test your restores and read [Known Limits & Caveats](known-limits.md) before relying on DDD for critical workloads.

## Guides

1. **[Why DDD & How It Compares](why-ddd.md)** — What sets DDD apart from volume/filesystem backup tools, the 2 a.m. failure modes it guards against, and honest trade-offs.
2. **[Getting Started & Configuration](getting-started.md)** — Running DDD with `docker run` or `docker compose`, updating, securing access, Web UI overview, network-drive mount guard, and every environment variable.
3. **[Backups, Databases & Hooks](backups.md)** — Zero-config discovery, Golden Record, database strategies (PostgreSQL, MySQL, MariaDB, MongoDB, SQLite, Redis, etc.), incremental backups, saving unpullable images, exclusions, crash-safe hooks, scheduled jobs, retention, and retries.
4. **[Guided Restore & Moving Hosts](restore.md)** — 4-step Restore Wizard, Compose + Data vs Direct/Sandbox restore, atomic stack rollback, browsing & restoring single files, database/image version matching, CIFS/NFS network drives, moving an app (`--app-folder`), and moving DDD itself (`config export`/`import`).
5. **[Encryption & Offsite Copies](encryption-and-offsite.md)** — `age` X25519 keys & passphrases, key rotation, decrypting without DDD, append-only S3 (Object Lock & least-privilege IAM), WebDAV folders, copies on another drive (`/offsite`), and bare-metal recovery.
6. **[CLI, REST API & MCP Integration](cli-and-mcp.md)** — Command-line reference, `--json` & exit codes, Bearer tokens, synchronous REST (`?wait=true`), `/llms.txt`, and MCP over HTTP or stdio.
7. **[Monitoring, Checks & Metrics](monitoring.md)** — Notifications, heartbeats, `/api/health`, monthly archive verification, isolated automated restore drills, and Prometheus `/metrics` with alert examples.
8. **[Known Limits & Caveats](known-limits.md)** — Tested environments, platform/filesystem/DB limits, and security boundaries.
9. **[Architecture & Building from Source](building.md)** — Compiling with Blood `0.0.28` (`amd64` and `arm64`), multi-arch Docker images, module overview, unit tests, and Docker-in-Docker drill suites.
10. **[Setup Guide for AI Agents](ai-setup.md)** — What an AI should look at, ask, set up, and report when it is told "help me set this up".

---

[Contributing](../CONTRIBUTING.md) · [Security Policy](../SECURITY.md) · [MIT License](../LICENSE)
