[← Back to README](../README.md) · [All Docs](README.md)

# Guided Restore & Moving Hosts

Most Docker backup tools hand you a tarball and leave reconstruction to you. DDD treats restore as a **transactional, pre-flighted workflow** — verifying checksums, checking host conflicts, holding old data aside for crash-safe rollback, matching database/image versions, and relocating paths when moving machines.

## Guided Restore Flow

Every restore follows the same safe sequence — in the Web UI (**Backups → Restore** drawer) and via `/ddd restore`:

1. **Select Archive** from the list (or fetch one from offsite storage first).
2. **Inspect** — Shows the Golden Record, files, and when every checksum was last compared. An archive that was never checked, has changed, or failed its last check is verified now.
3. **Pre-Flight Conflict Checks** — Compares the archive against the live Docker host: name collisions, running-container protection, host port collisions, missing networks, OS/architecture mismatch, non-root `UID:GID` notices, missing private images, and whether this is the same Docker host or a new one.
4. **Execute Restore** in Mode A or Mode B. Every checksum of what is restored is compared first, before any live data changes.

---

## Mode A vs Mode B

### Mode A — Safe Default (Compose + Data)
- Restores volume data with numeric **`UID:GID`** (`lchown`) and POSIX permissions (`chmod`) preserved.
- Generates a clean, downloadable `docker-compose.yml` and `.env` so you can review and start the workload yourself.
- **Volumes that already hold files are not replaced unasked:** the restore stops before changing anything until you allow it with `--replace-volumes` (`replace_volumes: true` in the REST API), or restore under another name.
- **Under the original names**, the original container has to be removed first, even when it is stopped. Otherwise the restore is refused.

### Mode B — Direct (In-Place) or Sandbox Clone
- **Sandbox Clone (default for CLI `/ddd restore <archive>`):**
  - Creates fresh target volumes and starts the container under a safe new name (`*-restored`, or original name if unused). **Never silently clobbers a running container.**
  - **Stays off the host:** Strips privileged mode, host devices, host namespaces, elevated capabilities, and loosened security options (and lists which ones were omitted). Host bind mounts and network drives go into ordinary Docker volumes unless you explicitly map a folder.
- **In-Place Restore (`--mode direct`):**
  - Restores one-to-one: container name, networks & aliases, published ports, limits, tmpfs, read-only root, security options, ulimits, sysctls, logging, labels, shared volumes, host bind folders at their original paths, and Compose/`.env` files in their project folder.
  - Requires the existing container to be removed first (DDD will not silently delete a running container).
  - Never overwrites a non-empty host folder unasked — pre-flight stops before changing anything until you explicitly allow replacing it or pick another path. A folder that cannot be checked is never written to, even with `replace_folders`.
  - Looks again right before it writes: if a container has started on a folder meanwhile, or files have appeared in one that was empty, nothing is changed.
  - Because in-place restore reapplies container privileges, **only restore in place from archives you trust**.

---

## Atomic Rollback & Stack All-or-Nothing Restore

- **Existing volumes:** When replacing an existing volume's contents, DDD holds the old data aside until extraction, database dump loading, and container creation succeed. If anything fails before startup, the old contents are restored automatically.
- **Full stacks:** When a stack restore replaces existing data, DDD stages all services together (`get_ready` → `fill` → `make_container` → commit → `start`). If any service fails before the commit point, the entire stack is rolled back — even after a crash or power cut (DDD finishes or rolls back interrupted restores on its next startup via `.ddd/restoring/`).
- On a clean host with nothing to replace, services that succeeded stay. Pass `--if-one-fails keep` (or `undo`) to override the default, or to restore a large stack one service at a time when disk space is tight.

---

## Incomplete Backups & Excluded Files

- **Files a backup missed:** When DDD cannot read a file, the backup says so (`files_missed`, and the first 100 paths in `missed_paths`), and pre-flight shows a warning. An in-place restore from it is refused, because replacing the old contents would delete the only copy of those files. Restore a sandbox clone instead, or accept it with `--allow-incomplete` (`allow_incomplete: true`, or the checkbox in the **Restore** drawer).
- **Files you excluded:** They stay on this computer when a volume or folder is replaced. DDD checks that they can be brought back before it deletes anything old, and otherwise undoes the restore. If bringing them back fails after that point, the restore reports an error, names the `.ddd-keeping-*` folder they are in, and does not start the container.

---

## Database & Image Version Matching

- **Databases:** If a PostgreSQL, MySQL, MariaDB, or MongoDB container was backed up live, DDD rebuilds the database from its logical dump in a private helper container (unless that dump has only one of its databases, and the files are there). If it was paused or stopped for the backup, its raw data files are restored directly. (`db_source` overrides this choice.)
- **Database version differences:** DDD compares the database version recorded in the Golden Record against the image available on the target host:
  1. If the available image cannot open the old data files, DDD pulls the exact recorded image (giving it its own tag so existing local tags stay untouched).
  2. Failing that, DDD loads the logical dump into the newer version.
  3. Failing that, DDD stops before modifying anything.
- **Container images:** If a different build of an image is already present locally, DDD uses it and tells you. Set `image_source: "backup"` to insist on the exact recorded image.

---

## Browsing & Restoring Single Files

Missing just one config file or folder?

1. Open any archive under **Backups** (works with encrypted archives, incremental backups, and stack bundles).
2. Browse the folder tree or search by filename.
3. Download a single file/folder, or **put it back where it came from** while the container stays running and everything else remains untouched. Existing files are only overwritten if you allow it.

From the CLI:

```bash
docker exec ddd /ddd list <archive> data/volumes
docker exec ddd /ddd restore <archive> --file <path>
```

*(Note: Individual files of a PostgreSQL, MySQL, MariaDB, or MongoDB server cannot be restored back into a live database directory because database files only work together as a set; you can still extract them to another folder.)*

---

## Network Drives (CIFS / NFS)

- On an **in-place** restore, DDD tests connectivity and reconnects CIFS/NFS volumes using the network address and credentials from the backup, and **never writes archive data onto the network drive**.
- If the network share cannot be reached, the restore stops before making changes — you can supply updated address/credentials or switch to an ordinary Docker volume.
- Sandbox clones always substitute an ordinary Docker volume so a test clone cannot modify your NAS.

---

## Moving an App to Another Folder or OS

When restoring on a different host (or reorganizing your disk), you can relocate the whole app into one folder:

- Choose a target folder in the **Restore** drawer (or pass `--app-folder <path>`, plus `--app-from <old-path>` if the archive doesn't record the app's original root).
- Compose files, `.env`, and all bind-mounted folders inside the app move together, preserving their relative layout.
- Moving across operating systems (e.g., Linux `/home/me/app` → Windows `C:\Docker\app`), DDD suggests an appropriate destination and flags any lines in Compose files that still reference the old absolute path.
- Only bind mounts that lived *outside* the app folder (such as an external drive that doesn't exist on the new host) ask for a new path.
- On Docker Desktop for Windows, DDD refuses to restore into ephemeral Linux-VM paths that disappear on restart, and places Linux database data into Docker volumes so database servers start cleanly.

---

## Moving DDD Itself to a New Computer

1. Start DDD on the new host with the same `DDD_ENCRYPTION_KEY` and offsite storage environment variables.
2. Open **Settings → Storage & offsite** (or use the CLI) to import your jobs, per-container settings, and general settings from a file or directly from offsite storage:
   ```bash
   # On the old host:
   docker exec ddd /ddd config export > ddd-config.json

   # On the new host:
   docker exec -i ddd /ddd config import - < ddd-config.json
   # Or fetch the newest automatic config copy from offsite storage:
   docker exec ddd /ddd config import --from-offsite
   ```
3. Preview the diff DDD reports, confirm the import, then go to **Backups** to bring back archives from offsite storage and restore them.

*(Notification URLs, tokens, and container hook commands are treated as secrets: they are only included in exported files when requested, and automatically encrypted when DDD has a key. Environment variables are not stored in the config file.)*

---

[← Previous: Backups, Databases & Hooks](backups.md) · [All Docs](README.md) · [Next: Encryption & Offsite Copies →](encryption-and-offsite.md)
