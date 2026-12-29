# Changelog

Release notes for DDD. [`.github/workflows/release.yml`](.github/workflows/release.yml) publishes each `## vX.Y.Z` section directly to GitHub Releases when its tag is pushed.

## v0.1.3

### Data-safety and reliability hardening

This release fixes a broad set of restore, backup-consistency, retention, container-lifecycle and offsite edge cases across the codebase. Updating is strongly recommended for anyone running v0.1.x.

### Behaviour changes to know

- **`mode: "compose"` no longer overwrites non-empty volumes by default:** Pass `replace_volumes: true` (`--replace-volumes` in the CLI) to overwrite existing volumes with data, and remove or rename a colliding container (even if stopped) when targeting the original name. (#16)
- **Incomplete backups require explicit opt-in for in-place restore:** Archives with missed/unreadable files now surface the count in pre-flight and require `allow_incomplete: true` (`--allow-incomplete`, or the wizard checkbox) before replacing existing data. (#16)
- **Standalone MongoDB and MyISAM/Aria consistency:** In `auto` mode, standalone MongoDB now briefly stops for a consistent file copy (keeping `mongodump` as an extra), and MySQL/MariaDB dumps lock writes when non-transactional MyISAM/Aria user tables are present. (#14)

### Fixed

#### Restore safety & crash recovery
- **Deferred recovery guards:** An interrupted restore is no longer rolled back over volumes or folders that an app has written to since; recovery waits when a target drive is not mounted yet, and handles lost Docker replies without dropping recovery notes. (#17)
- **Durability before deleting old data:** Restored files are flushed to disk (`syncfs`) before old files are removed, and `atomic_write_text` now syncs the parent directory after rename. (#17)
- **Worker cleanup boundaries:** Startup cleanup now requires DDD's `ddd.worker=true` label in addition to the `ddd-worker-*` name prefix, and dump volumes require a non-empty owner. (#17)
- **Folders, excluded files & case collisions:** Excluded folders containing non-UTF-8 child names come back whole without starting the app on missing files; host folders are re-checked right before unpacking and fail closed when their state is unknown; case-only filename collisions on case-insensitive drives stop cleanly instead of silently overwriting; failed `if_one_fails: keep` services clear deleted shared volumes so subsequent services recreate them properly. (#16)

#### Backup integrity & databases
- **Unreadable files & single-file SQLite WAL:** Files or mounts whose `lstat` fails (stale NFS, dead FUSE, I/O error, overlong paths) are now counted as missed (`partial`) instead of "deleted while running". Single-file SQLite bind mounts in WAL mode warn and mark `partial` when a `-wal` file exists outside the mount. (#14)
- **Database dumps & settings:** Partial single-database fallback dumps (e.g., when superuser credentials are unavailable) now warn and stop the server for a consistent file copy instead of claiming a full-server dump. Extra user files in database data folders (such as PostgreSQL TLS certificates and `conf.d/`) are preserved across incremental backups and dump restores, while nested mounts inside `$PGDATA` are left alone. (#14)
- **Quiesce verification:** Containers are inspected before release to verify they actually stayed stopped or paused throughout the copy, and `restarting` containers are stopped instead of treated as idle. (#14)

#### Container lifecycle, retention & offsite
- **Never leave containers wedged:** Failed container resumes and unstarted post-hooks are marked `partial`, send alerts, and keep retrying in the background until Docker accepts them. Explicit `stop` mode on `--rm` (`AutoRemove`) containers downgrades to `pause` with a warning, concurrent backups of the same container are serialized, and `?sync=1` / `?wait=true` / MCP backups now run through the job queue so graceful DDD shutdown resumes containers. (#15)
- **Secret redaction in failure logs:** Container secret environment values and URL credentials are scrubbed before failure logs are stored, notified, or returned by read-only APIs. (#15)
- **Damaged backups & retention:** Incrementals no longer build on a full backup that failed its check (starting a fresh full backup instead), and retention ignores damaged chains, skips pruning while a restore/drill runs, and protects newly created backups from future-dated archives. (#13)
- **Offsite & state resilience:** Local-only (`offsite: false`) archives stay local even if their job is deleted; mirrored deletion and config-snapshot pruning only touch copies owned by this DDD; WebDAV 413/507 and oversized S3 uploads no longer wedge the queue or spam false "works again" alerts; unreadable or corrupt state/settings files fail closed and are preserved as `.damaged` instead of being treated as empty. (#13)

### Toolchain

- Upgraded Blood compiler and TLS dependencies to **Blood `0.0.26`**. (#12)

### How to update

With Compose: `docker compose pull && docker compose up -d`. With `docker run`, see [Updating DDD](https://github.com/Sublegend/DDD/blob/v0.1.3/docs/getting-started.md#updating-ddd). Backups, jobs and settings stay.

DDD is written in Blood, an early pre-alpha language. See the [known limits](https://github.com/Sublegend/DDD/blob/v0.1.3/docs/known-limits.md).

## v0.1.2

### Moving incremental backups is easy now

An incremental backup can only be restored together with its full backup. DDD now takes care of that for you. (#10)

- **Download:** choose which backups to include. The full one always comes along, and you get a single `.tar`.
- **Upload:** upload that `.tar` and DDD asks which backup you want to restore. You can also select several files at once.
- **Missing full backup:** DDD asks for it by name, then takes you back to the backup you wanted to restore.
- **By hand:** copy the `.tar` into the backup folder and an **Unpack** button appears above the list.
- **Without DDD:** while you have incremental backups, a `README.txt` in the backup folder says which files belong together.
- **Command line:** `ddd download` and `ddd unpack`.

**Update every computer that runs DDD.** Version 0.1.1 and older cannot read the combined `.tar`. There, open it with any tar program and upload the backups in it one by one.

### Also new

- **Backups open at once** and are verified when you ask for it. Stack backups are verified without unpacking them first, which helps on network shares. (#8)
- **Restore previews** no longer read a backup again that already passed its check. The restore itself still checks everything. (#8)
- **Verify covers what belongs together:** the full backup and its incremental ones, also after an upload. (#10)
- **The logo** is in the app, and the header fits on phones. (#9, #10)

### Fixed

- A backup that was deleted and brought back under the same name could show **Not checked** for up to a month. It is now checked soon by itself. (#10)
- A stack backup that lists no services was reported as verified. It is now refused. (#8)

### How to update

With Compose: `docker compose pull && docker compose up -d`. With `docker run`, see [Updating DDD](https://github.com/Sublegend/DDD/blob/v0.1.2/docs/getting-started.md#updating-ddd). Backups, jobs and settings stay.

DDD is written in Blood, an early pre-alpha language. See the [known limits](https://github.com/Sublegend/DDD/blob/v0.1.2/docs/known-limits.md).

## v0.1.1

### Update if you back up PostgreSQL

In v0.1.0, some restores of a database that is loaded from its dump failed. **The backups are fine**: update, then restore them again.

- **PostgreSQL with its data in a host folder** could not be restored to a computer where that folder was missing or empty. This is the usual case when you move to a new computer. (#4)
- Restores of a database whose volume or folder is shared with another service of the stack, or that lies below two other mounted folders, now work. (#4)

### New

- **Set up from the command line:** `ddd containers`, `ddd settings` and `ddd schedule` find what is there, leave out media, and create and run jobs. `ddd containers --sizes` shows how large each mount is. (#2, #6)
- **For AI agents:** a guide at `/llms.txt` or `ddd llms`, and MCP tools for backup settings and for running a job. (#1, #5)
- **REST API:** `POST /api/schedules/<id>/run?wait=true` answers when the job is over. Mounts that look like media are marked. (#2)
- **Docs:** backups to a NAS from Docker Desktop on Windows, and how to update DDD. (#1, #7)

### How to update

With Compose: `docker compose pull && docker compose up -d`. With `docker run`, see [Updating DDD](https://github.com/Sublegend/DDD/blob/v0.1.1/docs/getting-started.md#updating-ddd). Backups, jobs and settings stay.

DDD is written in Blood, an early pre-alpha language. See the [known limits](https://github.com/Sublegend/DDD/blob/v0.1.1/docs/known-limits.md).

## v0.1.0

Initial public release of DDD (`v0.1.0`), written in pure Blood (`0.0.25`) as a single static musl binary inside a `FROM scratch` container (`linux/amd64` and `linux/arm64`).
