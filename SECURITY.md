# Security Policy

## Reporting a Vulnerability

Please report security vulnerabilities **privately** rather than opening a public GitHub issue.

- Use **GitHub Private Vulnerability Reporting** under the **Security → Advisories** tab of this repository.
- Include a clear description of the issue, reproduction steps (or a proof of concept), and affected version/commit.

We handle reports on a best-effort basis (DDD is a lightly maintained hobby project), and pull requests or forks addressing security issues are welcome.

---

## Early Pre-Alpha Compiler & Cryptography Disclosure

- **Early Pre-Alpha Compiler / Runtime:** DDD `v0.1` is written in pure [Blood](https://github.com/anomalyco/blood) (`0.0.25`), an **early pre-alpha** language and compiler with known ownership-checker gaps that is **not yet certified, production-hardened, or independently audited**.
- **Outbound TLS:** `https://` requests (S3, WebDAV, notifications, heartbeats) use Blood's own `tls` package (TLS 1.3 only), which is an early implementation that has not yet been audited.
- **Archive Encryption:** Encrypted archives use the [`age`](https://age-encryption.org) format (X25519 keys and scrypt passphrases). While archives can be verified and decrypted with the standard `age` CLI, DDD's implementation has not undergone a third-party security audit.
- See [Known Limits & Caveats](docs/known-limits.md) for the full list of tested boundaries.

---

## Threat Model & Hardening Notes

1. **Docker Socket Access:** DDD mounts `/var/run/docker.sock`, which is equivalent to root on the Docker host.
   - Keep port `8080` bound to `127.0.0.1` unless protected by `DDD_PASSWORD` (and/or `DDD_API_TOKEN`) and placed behind a trusted reverse proxy / VPN.
   - Never expose an unauthenticated DDD instance to untrusted networks.
2. **Untrusted Archives:**
   - Sandbox clones strip privileged mode, host devices, host namespaces, elevated capabilities, and loosened security options.
   - Restoring **in place** (`--mode direct`) restores those container privileges — only restore archives you trust.
   - Checksums detect accidental corruption, not forgery by an attacker who can already write to `/backups`. Encryption detects tampering, though anyone holding the public key can create new archives.
3. **Data at Rest & in Flight During Backups:**
   - Without `DDD_ENCRYPTION_KEY` / `DDD_ENCRYPTION_PASSPHRASE`, archives are unencrypted and contain container environment variables (unless `--no-secrets` is used).
   - While a backup runs, temporary database dumps, saved images, and settings briefly exist unencrypted in the backup folder, and file index caches in `/backups/.ddd/` are stored unencrypted. Archive filenames and container names inside stack `.tar` bundles are always readable. If the host disk itself is untrusted, use full-disk encryption.
4. **Rate Limiting & Tokens:**
   - Login attempts and invalid Bearer tokens are rate-limited per client IP (`429` after 20 wrong tokens within a minute). Behind a reverse proxy, all users share the proxy IP unless configured carefully.
   - Generate long random tokens (e.g., `openssl rand -hex 32`) and use `DDD_READONLY_TOKEN` for read-only consumers such as Prometheus scraping.
5. **Sensitive Host Paths:**
   - Restores refuse to write into system paths (`/`, `/proc`, `/sys`, `/dev`, `/run`, `/etc`, `/lib/modules`), Docker data paths, DDD's own backup folder, or hidden directories and `bin` under `/root` — including via host symlinks.
   - Restored files on host bind mounts have setuid/setgid bits stripped.
