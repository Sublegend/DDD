# Changelog

Release notes for DDD. [`.github/workflows/release.yml`](.github/workflows/release.yml) publishes each `## vX.Y.Z` section directly to GitHub Releases when its tag is pushed.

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
