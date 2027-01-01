# Contributing to DDD

Thank you for your interest in contributing to DDD! DDD is written in pure **[Blood](https://github.com/anomalyco/blood) (`0.0.30`)** and packaged as a single static musl binary inside a `FROM scratch` Docker image.

> [!NOTE]
> **Maintenance & Toolchain Note:** DDD is an AI-driven hobby project and is not actively maintained on a fixed schedule — pull requests and forks are very welcome, though review times are best-effort. Blood `0.0.30` is an **early pre-alpha** language/compiler; check [Architecture & Building from Source](docs/building.md) for toolchain setup details before submitting PRs.

## Prerequisites

- **Linux** (WSL2 works well — `blood/build.sh` builds on native Linux ext4)
- **Blood `0.0.30`** compiler (`blood toolchain install 0.0.30`); `blood/build.sh` downloads and SHA-256-verifies the pinned Debian musl sysroot (`amd64` / `arm64`) automatically
- **clang** (18 or newer for `arm64`), **ld.lld**, **git**, **curl**, **tar** (with `xz`)
- **Docker** (with BuildKit, for building the `FROM scratch` image and running end-to-end drills)
- **Python 3.10+** (for the external Docker-in-Docker drill harnesses in `blood/drill/`)
- **Node.js** (for syntax-checking embedded Web UI JS via `node --check` and running `ui_e2e.mjs`)

## Project Structure

```text
blood/
├── Dockerfile              # Multi-arch FROM scratch image
├── docker-compose.yml      # Ready-to-run Compose example
├── build.sh                # Typecheck, unit tests, static musl build (amd64 & arm64)
├── package.blood           # Blood package manifest
├── package.lock            # Pinned Blood TLS dependencies
├── ca-certificates.crt     # Mozilla CA bundle for outbound HTTPS/TLS
├── src/                    # Pure Blood source modules & unit tests (tests.blood)
└── drill/
    ├── restore_drill.py    # End-to-end Docker-in-Docker backup/restore drill suite
    ├── attack_checks.py    # HTTP/auth/CSRF/Zip-Slip/Slowloris security test suite
    ├── chaos_checks.py     # Kills DDD and workers mid-flight, missing/full drives, damaged archives
    ├── edge_checks.py      # Full disk, unmounted drive, key rotation, MySQL/MariaDB, ARM checks
    └── ui_e2e.mjs          # End-to-end Web UI tests in a real browser
docs/                       # User and developer documentation
```

See [docs/building.md](docs/building.md) for the architecture map and build details.

## Build & Test Workflow

On Linux (or Windows/WSL2, where `blood/build.sh` copies sources to native Linux ext4 `/tmp/blood-ddd-v01` for fast incremental checks):

```bash
# Typecheck and ownership verification
bash blood/build.sh check

# Run all Blood unit tests (blood/src/tests.blood) — run as a non-root user
bash blood/build.sh test

# Compile static musl binary (amd64; use build-arm64 for 64-bit ARM)
bash blood/build.sh build

# Run check + test + build (both amd64 and arm64) together
bash blood/build.sh all

# Build the FROM scratch Docker image
docker build -t ddd:v0.1 -f blood/Dockerfile blood
```

### End-to-End Drills & Security Checks

Any change touching backup, restore, encryption, offsite storage, verification, or auth should pass the external Docker-in-Docker suites:

```bash
docker build -t ddd:drill -f blood/Dockerfile blood
python blood/drill/restore_drill.py up
python blood/drill/restore_drill.py run
python blood/drill/restore_drill.py down
python blood/drill/attack_checks.py
python blood/drill/chaos_checks.py
python blood/drill/edge_checks.py
node blood/drill/ui_e2e.mjs
```

### Web UI Checks

The Web UI is embedded directly inside `blood/src/web_ui.blood` with zero Node build pipeline and zero CDN dependencies. Whenever you edit embedded JavaScript, extract and verify syntax with `node --check`.

## Guidelines

- **Conventional commits:** Use `feat(scope): ...`, `fix(scope): ...`, `perf(scope): ...`, `test(scope): ...`, `docs: ...`, `chore(scope): ...`.
- **Keep build artifacts gitignored:** Do not commit `.blood/` build caches or compiled `blood/bin/` binaries.
- **FFI symbols:** Any C function DDD calls must also be listed under `ffi.symbols` in `blood/package.blood`, otherwise `blood test` refuses to run.
- **Line endings in embedded shell scripts:** Pass embedded container shell scripts through `ddd.orchestrator.script_text` so Windows checkouts don't inject `\r`.
- **Concurrency:** Provide `std.sys.Unix.Live` inside spawned concurrent HTTP tasks (`std.sys.Unix` is not `shareable`).
- **Tests required:** Add unit tests in `blood/src/tests.blood` and, for backup/restore/security behavior, a corresponding scenario in `blood/drill/`.

## Security & License

- Please report security vulnerabilities privately — see [SECURITY.md](SECURITY.md).
- By contributing, you agree that your contributions are licensed under the [MIT License](LICENSE).
