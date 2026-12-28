# Changelog

Release notes for DDD. [`.github/workflows/release.yml`](.github/workflows/release.yml) publishes each `## vX.Y.Z` section directly to GitHub Releases when its tag is pushed.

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
