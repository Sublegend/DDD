[← Back to README](../README.md) · [All Docs](README.md)

# Encryption & Offsite Copies

## Archive Encryption (`age`)

DDD encrypts archives before they reach the disk using the standard [`age`](https://age-encryption.org) format (X25519 keys or scrypt passphrases), so your backups can always be decrypted without DDD.

### Generate a Key

DDD generates standard `age` X25519 keys itself — no separate `age` install required:

```bash
docker run --rm ghcr.io/sublegend/ddd:v0.1 keygen
# public key: age1...
AGE-SECRET-KEY-1...
```

If DDD is already running, you can also run `docker exec ddd /ddd keygen` (or use `age-keygen` if you have `age` installed).

Pass the `AGE-SECRET-KEY-1...` line to DDD via `DDD_ENCRYPTION_KEY`, or redirect the output straight into a key file (DDD ignores `#` comment lines) and mount it via `DDD_ENCRYPTION_KEY_FILE`:

```bash
docker run --rm ghcr.io/sublegend/ddd:v0.1 keygen > ddd.key
chmod 600 ddd.key
```

**Store a backup copy of the key off the host** (for example, in your password manager). Without the key, nobody can open the archives.

### How Encrypted Archives Work

- Container archives end in `.tar.gz.age`; stack bundles end in `.age.tar`.
- DDD verifies, browses, and restores encrypted archives the same as unencrypted ones; older unencrypted archives continue to work.
- If a configured key is invalid or unusable, DDD refuses to write backups and alerts you rather than silently falling back to unencrypted output.
- **Passphrases:** Set `DDD_ENCRYPTION_PASSPHRASE` (or `_FILE`) if you prefer a passphrase instead of a key. Using a passphrase takes ~130 MiB RAM for ~0.5 s per encrypt/decrypt. If both a key and a passphrase are set, the key encrypts new archives and the passphrase is only used to decrypt older ones.

### Key Rotation

Put the **new** key on the first line of `DDD_ENCRYPTION_KEY` (or key file) and keep older keys on subsequent lines for as long as you need to read old backups. Archives encrypted with a removed key are shown as **locked** (not damaged), as are incremental backups whose base full backup used the removed key.

### Decrypting Without DDD

With your secret key saved in `key.txt`:

```bash
# Single container archive
age -d -i key.txt web_1798210042.tar.gz.age | tar xz

# One container inside a stack bundle
tar xOf stack_blog_1798210042.age.tar containers/blog-web-1.tar.gz.age \
  | age -d -i key.txt \
  | tar xz
```

---

## Offsite Copies (S3, WebDAV & Another Drive)

Configure an **S3-compatible bucket**, a **WebDAV folder**, or **another mounted drive** to automatically mirror backups. Use one of them; DDD refuses to copy when more than one is set.

> [!IMPORTANT]
> Always combine offsite copies with `DDD_ENCRYPTION_KEY` so the remote storage provider cannot read your backups or container secrets.

### Option 1: S3-Compatible Bucket

```yaml
environment:
  DDD_S3_ENDPOINT: "https://s3.eu-central-003.backblazeb2.com"
  DDD_S3_BUCKET: "my-backups"
  DDD_S3_PREFIX: "home-server/"          # give each host its own prefix
  DDD_S3_ACCESS_KEY: "..."
  DDD_S3_SECRET_KEY: "..."
  DDD_ENCRYPTION_KEY: "AGE-SECRET-KEY-1..."
```

*(Append `_FILE` to `DDD_S3_ACCESS_KEY`, `DDD_S3_SECRET_KEY`, or `DDD_ENCRYPTION_KEY` to load them from Docker secrets.)*

**Ransomware / Compromised-Host Protection:**
- DDD's S3 key only needs **`s3:ListBucket`**, **`s3:PutObject`**, and **`s3:GetObject`**.
- DDD never overwrites an existing object and never deletes remote objects unless you explicitly enable **Offsite pruning → Mirror local retention** under **Settings**.
- For maximum protection, enable **S3 Object Lock** with a default retention period (e.g., 30 days) longer than your local retention window (remember that an incremental backup requires its base full backup), paired with a bucket lifecycle rule to expire old objects.

### Option 2: WebDAV Folder (e.g., Nextcloud)

```yaml
environment:
  DDD_WEBDAV_URL: "https://cloud.example.com/remote.php/dav/files/user/backups/nas"
  DDD_WEBDAV_USER: "user"
  DDD_WEBDAV_PASSWORD: "..."             # in Nextcloud, create an app password under Settings -> Security
  DDD_ENCRYPTION_KEY: "AGE-SECRET-KEY-1..."
```

- DDD creates the remote folder if it does not exist, uploads to `<name>.uploading`, and renames without overwriting existing files.
- Because WebDAV credentials can typically delete files if the host is compromised, enable server-side snapshots or versioning on your WebDAV server if available.

### Option 3: Another Drive (`/offsite`)

```yaml
volumes:
  - ddd-data:/data
  - /mnt/usb/ddd:/offsite
```

- Nothing else to set: DDD finds the mount by itself (`DDD_OFFSITE_DIR` names another folder). It copies every archive under the name `<name>.uploading` and gives it its real name once it is flushed to disk. Existing files are never replaced.
- The folder must be on another drive to be worth anything. DDD refuses one that is the same as, inside of, or around the data, work, or backup folder.
- **Unplug it whenever you like:** DDD leaves its marker `.ddd-mount-ok` on the drive. While the drive is away it writes nothing, says so under **Settings**, and goes on by itself once the drive is mounted again. A container does not see a drive that is mounted at its source after it started, so restart DDD then. To go without the restart, mount the folder *above* the drive with `rslave` and name the folder yourself: `- /mnt:/mnt:rslave` and `DDD_OFFSITE_DIR: "/mnt/usb/ddd"`.
- A drive that is always connected shares the fate of the host (theft, fire, ransomware). Swap disks, or use S3 with Object Lock, for real distance.

---

## Upload Behavior & Recovery on an Empty Host

- **Order & resumability:** Newest archives upload first, with base full backups uploaded before incremental backups that depend on them. Large S3 uploads resume across restarts; interrupted uploads to WebDAV or another drive restart from the beginning.
- **Automatic config backups:** Whenever jobs or settings change, DDD also uploads a small config snapshot (`ddd-config_<time>.json[.age]`) alongside your archives. If **Mirror local retention** is enabled, DDD keeps the newest 50 config copies.
- **Keep a job local:** Individual jobs can opt out of offsite copying. Their archives stay local even after the job is deleted, and switching a job to local ends an upload of its archives that is under way. Copies that are already offsite stay there. A local full backup is still copied when an incremental backup of another job that goes offsite builds on it.
- **Bare-metal recovery:** Start DDD on a fresh host with the same offsite credentials (or the same drive at `/offsite`) and `DDD_ENCRYPTION_KEY`. Import your configuration via **Settings → Storage & offsite** (or `/ddd config import --from-offsite`), then open **Backups** to list offsite archives and click **Bring back** — DDD automatically fetches both an incremental archive and its base full backup.

---

## Tested Providers & TLS Caveats

> [!WARNING]
> - **S3:** Full upload + bring-back has been tested end-to-end with **MinIO**. AWS S3, Backblaze B2, and Wasabi accepted DDD's TLS connection, but full backup/restore cycles have not yet been verified on them. Cloudflare R2 is untested. **Always run a test upload and bring-back before relying on any provider.**
> - **WebDAV:** Tested with **Apache 2.4** (over `https://`) and **Nextcloud 35** (over `http://`). Hetzner Storage Box, Synology, and others are untested. Only HTTP Basic auth is supported (not Digest).
> - **TLS:** Outbound `https://` requires **TLS 1.3** and uses Blood `0.0.30`'s early pre-alpha, unaudited `tls` package. Redirects are not followed. See [Known Limits & Caveats](known-limits.md) for the full list of boundaries.
> - **No SFTP:** DDD ships as a single `FROM scratch` binary and Blood does not yet have an audited SSH library. Use WebDAV or S3 instead (for example, Hetzner Storage Box supports WebDAV).

---

[← Previous: Guided Restore & Moving Hosts](restore.md) · [All Docs](README.md) · [Next: CLI, REST API & MCP Integration →](cli-and-mcp.md)
