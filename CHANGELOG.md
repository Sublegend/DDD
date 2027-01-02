# Changelog

Release notes for DDD. [`.github/workflows/release.yml`](.github/workflows/release.yml) publishes each `## vX.Y.Z` section directly to GitHub Releases when its tag is pushed.

## v0.1.6

### Unified web page and live backup progress

This release brings all four tabs of the web page into one layout, shows what a running backup is doing step by step, and fixes duplicate job names and hidden backup panels.

### New

- **One layout across Docker, Backups, Jobs and Settings:** opening an item folds its table into a side rail, shows the item beside it, and opens follow-up tasks (container settings, restore, offsite copies, password change) in a drawer on top. On a phone, panes and drawers slide over the page. Stacks and backup groups fold by clicking their name, `Esc` closes one layer at a time, and unsaved edits survive tab switches and live updates. (#41)
- **Settings in groups or all on one page:** a **Groups | All** toggle beside the Settings heading switches between the four groups and a single page with every section, keeping unsaved edits and remembering your choice. (#41)
- **Live sub-step progress during backups:** running backups now report what they are doing right now (copying files, bundling, verifying, moving) with a real percentage where the size is known or bytes copied so far. Single-target backups show one bar; multi-target jobs show both the target count and the current step. (#39)
- **Expandable job queue:** when several backups run or wait, the bar at the top shows how many are running and waiting and opens a list with each job's current step and its own **Cancel** button. The bar stays visible on every tab and reports restores that finish while hidden. (#39, #41)

### Fixed

- **Panels stay clickable after hiding a running backup:** hiding an active backup no longer leaves the next panel or drawer unresponsive. (#40)
- **No duplicate backup job names:** creating or renaming a job to a name already taken by another job (trimmed, case-insensitive) is refused with a clear message across the web page, CLI, HTTP API (`409`) and MCP. Existing jobs that already share a name can still be paused or edited, and a failed save no longer leaves stale state in memory. (#42)
- **Cancelling a running backup reliably stops its worker:** DDD now retries stopping the worker container when Docker refuses the first call. (#39)

### Docs

- **Safer AI setup guide and Compose template:** tightened [`docs/ai-setup.md`](https://github.com/Sublegend/DDD/blob/v0.1.6/docs/ai-setup.md), `/llms.txt` and `blood/docker-compose.yml` to keep secrets in `.env`, avoid printing CIFS/NFS credentials via `docker volume inspect`, keep the UI bound to `127.0.0.1` until a password is set, and note Git Bash path conversion on Windows. (#38)
- **Updated Web UI docs:** refreshed the getting-started, backup, restore, encryption and monitoring guides for the four-tab layout and Settings groups. (#43)

### For monitoring and scripts

- Running job payloads now include `step`, `step_detail`, `step_done` and `step_total`; existing `stage` and `progress_pct` fields are unchanged. (#39)

### How to update

With Compose: `docker compose pull && docker compose up -d`. With `docker run`, see [Updating DDD](https://github.com/Sublegend/DDD/blob/v0.1.6/docs/getting-started.md#updating-ddd). Backups, jobs and settings stay as long as you keep your existing volumes mounted.

DDD is written in Blood, an early pre-alpha language. See the [known limits](https://github.com/Sublegend/DDD/blob/v0.1.6/docs/known-limits.md).

## v0.1.5

### Easier and safer to set up

This release makes DDD easier to set up, by hand or with an AI agent. It also shows the space that is really free on Docker Desktop, and the web page now works well on a phone.

> [!NOTE]
> **A new DDD now asks for a password at the first visit.** Until somebody has chosen one, it does nothing over the network; `docker exec` commands work.
>
> - **Existing setups keep working.** With `DDD_PASSWORD` nothing changes. Without one, DDD stays open as before and shows a reminder.
> - **Open the page soon after installing.** Whoever opens it first can choose the password.
> - **Scripts that install a new DDD and call its API** need `DDD_PASSWORD`, `DDD_API_TOKEN` or `DDD_AUTH=off`.

### New

- **Choose the password on the web page.** It can be changed under **Settings**. Forgot it? `ddd password reset` forgets it and signs everybody out. `DDD_PASSWORD` still works and takes precedence. (#26)
- **A setup guide for AI agents.** Ask an agent to "help me set this up" and point it to this repository. [The guide](https://github.com/Sublegend/DDD/blob/v0.1.5/docs/ai-setup.md) tells it to look first, ask only three questions, and never make up a password for you. (#23)
- **`ddd checkup` tells what is still open:** containers that no job covers, jobs that never ran, missing alerts or untested restores, mostly with the command that helps. Also as `GET /api/checkup` and the MCP tool `ddd_checkup`. (#30)
- **Alerts and restore tests without the web page:** `ddd alerts` and `ddd drill` set them up from the command line, and new MCP tools do the same. (#29)
- **Caches and network drives are marked** in the list of containers, as media folders already were. `--skip-caches` leaves caches out of a backup, and the web page asks about all three. Nothing is left out by itself. (#28)

### Fixed

- **Free space on Docker Desktop for Windows:** DDD showed what Docker's disk *may* grow to, often about 1 TB, instead of what is left on your drive. Now it shows the real number and the drive, such as "288.8 GiB free on C:". With less than 512 MB left, backups and restores are not started, and running ones are stopped and cleaned up. Where DDD cannot find out, such as on a Mac, it says "free space unknown". (#32)
- **The web page on a phone:**
  - Every list can be scrolled to its end. (#31)
  - An iPhone no longer stays zoomed in after signing in, and the keyboard no longer covers the field you type in. (#33)
  - Running backups show their whole name and time, and buttons keep clear of the round corners. (#34)
- **Jobs added right after a drive appeared are kept.** With `DDD_REQUIRE_MOUNT_MARKER`, such a job could be lost. DDD now also places the marker file itself in Docker volumes, on network drives and in the top folder of a drive. (#27)

### For monitoring and scripts

- `free_bytes` in `/api/health` is `null` when the free space is unknown, and `ddd_disk_free_bytes` is left out of the metrics then. (#32)

### Toolchain

- Upgraded the Blood compiler and TLS packages from `0.0.28` to **Blood `0.0.30`**. DDD still uses Blood's own TLS 1.3, which is unaudited. (#24, #36)

### How to update

With Compose: `docker compose pull && docker compose up -d`. With `docker run`, see [Updating DDD](https://github.com/Sublegend/DDD/blob/v0.1.5/docs/getting-started.md#updating-ddd). Backups, jobs and settings stay as long as you keep your existing volumes mounted.

DDD is written in Blood, an early pre-alpha language. See the [known limits](https://github.com/Sublegend/DDD/blob/v0.1.5/docs/known-limits.md).

## v0.1.4

### DDD's home is now `/data`

> [!NOTE]
> **The storage layout has changed. New setups mount one volume at `/data` instead of `/backups`.** The README, `docker-compose.yml` and docs all use the new layout.
>
> **An existing setup keeps working without any change.** With only `/backups` mounted, DDD keeps everything there, as before. To move to the new layout, pick one:
>
> - **Keep `/backups` and add `/data`** (`- ddd-data:/data`), best when your backups are on a NAS. At the first start DDD copies its settings to `/data` and renames the old folder to `/backups/.ddd.migrated`. Your archives stay where they are.
> - **Mount your old volume at `/data` instead** (`- ddd-backups:/data`). DDD moves the archives into `/data/backups` on the same disk.
>
> **Do not simply swap in the new `docker-compose.yml`:** its `ddd-data` volume is new and empty, so DDD would start without your jobs and backups. They are still in the old volume; mount it in one of the two ways above.
>
> [Full upgrade steps, and how to go back](https://github.com/Sublegend/DDD/blob/v0.1.4/docs/getting-started.md#from-v013-or-older-backups-or-data)

### New

#### Spread DDD over your disks (#19)

DDD finds these folders by itself when you mount them. Only `/data` is needed.

| Folder | Holds | Good place |
|---|---|---|
| `/data` | Jobs, settings, history and indexes | Local disk or SSD |
| `/staging` *(optional)* | Archives while they are written and checked | Fast local disk |
| `/backups` *(optional)* | Finished archives | NAS or large disk |
| `/offsite` *(optional)* | A second copy of every archive | USB disk or second NAS |

- **Shorter pauses with a NAS:** archives are written and checked on the local disk first, so containers no longer stay paused or stopped for slow network writes. The NAS only gets finished archives, and existing files are never replaced.
- **A missing drive no longer stops everything:** each folder is watched on its own. If `/backups` is away, the web page, jobs and settings keep working, and backups and restores are refused until it is back.
- **Settings next to your archives:** when archives have a folder of their own, DDD keeps a copy of its configuration beside them, so that drive alone is enough to rebuild. Without encryption, secrets are left out of the copy.

#### Offsite copies to another drive (#19)

Mount a USB disk or a second NAS at `/offsite` and DDD copies every archive to it. This is a third choice beside S3 and WebDAV; one of the three can be used at a time. Copying resumes when an unplugged drive is available again. If the drive is mounted after DDD started, [restart DDD or use an `rslave` mount](https://github.com/Sublegend/DDD/blob/v0.1.4/docs/encryption-and-offsite.md#option-3-another-drive-offsite).

#### Web page, API and monitoring (#19)

- **Settings → Storage** shows each folder, where it is mounted and its free space.
- When older archives are left on another disk, the web page offers to move them. DDD never does that without asking.
- The backup list is kept for a minute, which makes it faster on a NAS. **Refresh** reads it again.
- New metrics `ddd_folder_mounted` and `ddd_disk_free_bytes`, and `/api/status` as another name for `/api/health`.
- New settings `DDD_DATA_DIR`, `DDD_STAGING_DIR` and `DDD_OFFSITE_DIR` beside `DDD_BACKUP_DIR`, for folders with other names.

### Changed

- DDD never backs up its own folders (`/data`, `/staging`, `/backups`, `/offsite`) and never restores into them, also not through links. (#19)
- Leftover texts that named only `/backups` or S3 now fit every storage layout and offsite choice. (#20)

### Toolchain

- Upgraded the Blood compiler and TLS packages from `0.0.26` to **Blood `0.0.28`**. DDD still uses Blood's own TLS 1.3, which is unaudited. (#21)

### How to update

With Compose: `docker compose pull && docker compose up -d`. With `docker run`, see [Updating DDD](https://github.com/Sublegend/DDD/blob/v0.1.4/docs/getting-started.md#updating-ddd). Backups, jobs and settings stay as long as you keep your existing volumes mounted.

DDD is written in Blood, an early pre-alpha language. See the [known limits](https://github.com/Sublegend/DDD/blob/v0.1.4/docs/known-limits.md).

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
