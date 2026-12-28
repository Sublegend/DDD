#!/usr/bin/env python3
"""Release preparation, consistency checks, and changelog extraction for DDD.

Usage:
  python3 scripts/prepare-release.py 0.1.2          # bump version, update all README/SVG sizes, scaffold CHANGELOG.md
  python3 scripts/prepare-release.py 0.1.2 --no-sizes
  python3 scripts/prepare-release.py --check        # verify README/SVG sizes, version.blood, and CHANGELOG.md
  python3 scripts/prepare-release.py --extract-notes 0.1.2 --out notes.md --require --repo Sublegend/DDD
  python3 scripts/prepare-release.py --is-latest 0.1.2
"""

from __future__ import annotations

import argparse
import gzip
import io
import re
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERSION_FILE = ROOT / "blood" / "src" / "version.blood"
README_FILE = ROOT / "README.md"
BADGE_FILE = ROOT / "docs" / "assets" / "badge-image.svg"
CHANGELOG_FILE = ROOT / "CHANGELOG.md"
CA_FILE = ROOT / "blood" / "ca-certificates.crt"
AMD64_BIN = ROOT / "blood" / "bin" / "amd64" / "ddd"
ARM64_BIN = ROOT / "blood" / "bin" / "arm64" / "ddd"

SEMVER_RE = re.compile(
    r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:-([0-9A-Za-z.-]+))?$"
)
PLACEHOLDER_RE = re.compile(r"<!--\s*TODO|^\s*TODO:", re.IGNORECASE | re.MULTILINE)

# Regexes for the 6 size slots across README.md and docs/assets/badge-image.svg
RE_BADGE = re.compile(r"(\d+\.\d{2}) MiB FROM scratch")
RE_HERO = re.compile(
    r"(Single `)(\d+\.\d{2})( MiB` `FROM scratch` container \(`~)(\d+\.\d)( MiB` compressed\))"
)
RE_HOW = re.compile(
    r"(One static musl binary \(`/ddd`, `)(\d+\.\d{2})( MiB` `amd64` / `)(\d+\.\d{2})( MiB` `arm64`\))"
)
RE_TABLE_IMG = re.compile(
    r"(\| `FROM scratch` Docker image rootfs \(`amd64` / `arm64`, with Mozilla CA bundle\) \| \*\*)(\d+\.\d{2})( MiB\*\* / \*\*)(\d+\.\d{2})( MiB\*\* \*\(~)(\d+\.\d)( MiB compressed\)\* \|)"
)
RE_TABLE_BIN = re.compile(
    r"(\| Static musl binary \(`/ddd`, `amd64` / `arm64`\) \| \*\*)(\d+\.\d{2})( MiB\*\* / \*\*)(\d+\.\d{2})( MiB\*\* \|)"
)
RE_TABLE_H2H = re.compile(
    r"(\| Uncompressed Docker image \| \*\*)(\d+\.\d{2})( MiB\*\* \|)"
)


def parse_semver(raw: str) -> tuple[int, int, int, str | None]:
    ver = raw.lstrip("v")
    m = SEMVER_RE.match(ver)
    if not m:
        raise ValueError(f"invalid version '{raw}' (expected X.Y.Z or X.Y.Z-prerelease, no +build)")
    return int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4)


def fmt_mib(byte_count: int, decimals: int = 2) -> str:
    return f"{byte_count / (1024 * 1024):.{decimals}f}"


def measure_compressed_mib(bin_path: Path, ca_path: Path) -> str:
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", compresslevel=6, mtime=0) as gz:
        with tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as tf:
            tf.add(ca_path, arcname="etc/ssl/certs/ca-certificates.crt")
            tf.add(bin_path, arcname="ddd")
    return fmt_mib(len(buf.getvalue()), decimals=1)


def replace_exact(pattern: re.Pattern[str], repl: str, text: str, expected: int, label: str) -> str:
    new_text, count = pattern.subn(repl, text)
    if count != expected:
        raise RuntimeError(f"expected {expected} match(es) for {label}, found {count}")
    return new_text


def update_version_file(ver_str: str) -> None:
    major, minor, patch, _pre = parse_semver(ver_str)
    base = f"{major}.{minor}.{patch}"
    text = VERSION_FILE.read_text(encoding="utf-8")
    text = replace_exact(
        re.compile(r'^(pub const VERSION: str = ")([^"]+)(")', re.MULTILINE),
        rf"\g<1>{base}\g<3>",
        text,
        1,
        "VERSION constant in version.blood",
    )
    text = replace_exact(
        re.compile(r"^(/// Full release label \(`v)([^`]+)(`\) derived from `VERSION`\.)", re.MULTILINE),
        rf"\g<1>{base}\g<3>",
        text,
        1,
        "Full release label doc comment in version.blood",
    )
    text = replace_exact(
        re.compile(
            r"^(/// Short major\.minor image tag \(`v)([^`]+)(`\) derived from `VERSION`, matching `ddd:v)([^`]+)(`\.)",
            re.MULTILINE,
        ),
        rf"\g<1>{major}.{minor}\g<3>{major}.{minor}\g<5>",
        text,
        1,
        "Short image tag doc comment in version.blood",
    )
    VERSION_FILE.write_text(text, encoding="utf-8", newline="\n")


def update_sizes(
    amd64_img: str,
    arm64_img: str,
    amd64_bin: str,
    arm64_bin: str,
    compressed: str,
) -> None:
    readme = README_FILE.read_text(encoding="utf-8")
    readme = replace_exact(
        RE_HERO, rf"\g<1>{amd64_img}\g<3>{compressed}\g<5>", readme, 1, "README hero image size"
    )
    readme = replace_exact(
        RE_HOW, rf"\g<1>{amd64_bin}\g<3>{arm64_bin}\g<5>", readme, 1, "README How It Works binary size"
    )
    readme = replace_exact(
        RE_TABLE_IMG,
        rf"\g<1>{amd64_img}\g<3>{arm64_img}\g<5>{compressed}\g<7>",
        readme,
        1,
        "README Footprint rootfs row",
    )
    readme = replace_exact(
        RE_TABLE_BIN,
        rf"\g<1>{amd64_bin}\g<3>{arm64_bin}\g<5>",
        readme,
        1,
        "README Footprint binary row",
    )
    readme = replace_exact(
        RE_TABLE_H2H, rf"\g<1>{amd64_img}\g<3>", readme, 1, "README Head-to-Head image row"
    )
    README_FILE.write_text(readme, encoding="utf-8", newline="\n")

    badge = BADGE_FILE.read_text(encoding="utf-8")
    badge = replace_exact(
        RE_BADGE, f"{amd64_img} MiB FROM scratch", badge, 3, "badge-image.svg"
    )
    BADGE_FILE.write_text(badge, encoding="utf-8", newline="\n")


def git_tags() -> list[str]:
    out = subprocess.check_output(["git", "tag", "-l", "v*"], cwd=ROOT, text=True)
    return [line.strip() for line in out.splitlines() if line.strip()]


def previous_stable_tag(target_ver: str) -> str | None:
    t_maj, t_min, t_pat, _ = parse_semver(target_ver)
    target_tuple = (t_maj, t_min, t_pat)
    candidates: list[tuple[tuple[int, int, int], str]] = []
    for tag in git_tags():
        try:
            maj, mn, pat, pre = parse_semver(tag)
        except ValueError:
            continue
        if pre is not None:
            continue
        if (maj, mn, pat) < target_tuple:
            candidates.append(((maj, mn, pat), tag))
    if not candidates:
        return None
    candidates.sort()
    return candidates[-1][1]


def parse_changelog_sections(text: str) -> tuple[list[str], dict[str, str]]:
    """Return (ordered heading versions without leading 'v', mapping version -> body)."""
    order: list[str] = []
    sections: dict[str, str] = {}
    current: str | None = None
    buf: list[str] = []

    for line in text.splitlines():
        m = re.match(r"^##\s+v(\S+)\s*$", line)
        if m:
            if current is not None:
                sections[current] = "\n".join(buf).strip()
            current = m.group(1)
            order.append(current)
            buf = []
        elif line.startswith("## "):
            if current is not None:
                sections[current] = "\n".join(buf).strip()
                current = None
                buf = []
        elif current is not None:
            buf.append(line)

    if current is not None:
        sections[current] = "\n".join(buf).strip()
    return order, sections


def scaffold_changelog(ver_str: str) -> bool:
    ver = ver_str.lstrip("v")
    if CHANGELOG_FILE.exists():
        text = CHANGELOG_FILE.read_text(encoding="utf-8")
    else:
        text = "# Changelog\n\nRelease notes for DDD. `release.yml` publishes each `## vX.Y.Z` section directly to GitHub Releases.\n"

    order, _ = parse_changelog_sections(text)
    if ver in order:
        return False

    prev = previous_stable_tag(ver)
    commits: list[str] = []
    try:
        rev_range = f"{prev}..HEAD" if prev else "HEAD"
        out = subprocess.check_output(
            ["git", "log", "--no-merges", "--pretty=format:- %s", rev_range],
            cwd=ROOT,
            text=True,
        )
        commits = [
            ln
            for ln in out.splitlines()
            if ln.strip() and not ln.startswith("- chore(release):")
        ]
    except subprocess.CalledProcessError:
        commits = []

    draft_bullets = "\n".join(commits) if commits else "- Summarize user-facing changes here."
    entry = (
        f"## v{ver}\n\n"
        f"<!-- TODO: replace draft commit list with curated user-facing release notes -->\n\n"
        f"### Changes\n\n"
        f"{draft_bullets}\n\n"
        f"### How to update\n\n"
        f"With Compose: `docker compose pull && docker compose up -d`. "
        f"With `docker run`, see [Updating DDD](https://github.com/Sublegend/DDD/blob/v{ver}/docs/getting-started.md#updating-ddd). "
        f"Backups, jobs and settings stay.\n\n"
        f"DDD is written in Blood, an early pre-alpha language. "
        f"See the [known limits](https://github.com/Sublegend/DDD/blob/v{ver}/docs/known-limits.md).\n"
    )

    m = re.search(r"^##\s+", text, re.MULTILINE)
    if m:
        new_text = text[: m.start()] + entry + "\n" + text[m.start() :]
    else:
        new_text = text.rstrip() + "\n\n" + entry
    CHANGELOG_FILE.write_text(new_text, encoding="utf-8", newline="\n")
    return True


def cmd_check() -> int:
    errors: list[str] = []

    # 1. Check version.blood internal consistency
    vtext = VERSION_FILE.read_text(encoding="utf-8")
    vm = re.search(r'^pub const VERSION: str = "([^"]+)"', vtext, re.MULTILINE)
    if not vm:
        errors.append("blood/src/version.blood: could not find pub const VERSION")
    else:
        ver = vm.group(1)
        try:
            major, minor, _patch, pre = parse_semver(ver)
            if pre is not None:
                errors.append(f"blood/src/version.blood: VERSION should not contain prerelease suffix ({ver})")
            lm = re.search(r"^/// Full release label \(`v([^`]+)`\)", vtext, re.MULTILINE)
            if not lm or lm.group(1) != ver:
                errors.append(
                    f"blood/src/version.blood: doc comment label ({lm.group(1) if lm else 'missing'}) != VERSION ({ver})"
                )
            im = re.search(
                r"^/// Short major\.minor image tag \(`v([^`]+)`\) derived from `VERSION`, matching `ddd:v([^`]+)`\.",
                vtext,
                re.MULTILINE,
            )
            want_mm = f"{major}.{minor}"
            if not im or im.group(1) != want_mm or im.group(2) != want_mm:
                errors.append(f"blood/src/version.blood: short image tag doc comment does not match v{want_mm}")
        except ValueError as exc:
            errors.append(f"blood/src/version.blood: {exc}")

    # 2. Check all 6 size slots in README.md and docs/assets/badge-image.svg
    readme = README_FILE.read_text(encoding="utf-8")
    badge = BADGE_FILE.read_text(encoding="utf-8")

    badge_vals = RE_BADGE.findall(badge)
    if len(badge_vals) != 3 or len(set(badge_vals)) != 1:
        errors.append(f"docs/assets/badge-image.svg: expected 3 identical size labels, got {badge_vals}")

    m_hero = RE_HERO.search(readme)
    m_how = RE_HOW.search(readme)
    m_timg = RE_TABLE_IMG.search(readme)
    m_tbin = RE_TABLE_BIN.search(readme)
    m_th2h = RE_TABLE_H2H.search(readme)

    for name, match in [
        ("README hero tagline", m_hero),
        ("README How It Works binary line", m_how),
        ("README Footprint rootfs row", m_timg),
        ("README Footprint binary row", m_tbin),
        ("README Head-to-Head image row", m_th2h),
    ]:
        if not match:
            errors.append(f"README.md: could not match {name}")

    if badge_vals and m_hero and m_how and m_timg and m_tbin and m_th2h:
        img_slots = {
            "badge-image.svg": badge_vals[0],
            "README hero tagline": m_hero.group(2),
            "README Footprint rootfs (amd64)": m_timg.group(2),
            "README Head-to-Head image": m_th2h.group(2),
        }
        if len(set(img_slots.values())) != 1:
            errors.append(f"amd64 image size mismatch across docs: {img_slots}")

        comp_slots = {
            "README hero tagline": m_hero.group(4),
            "README Footprint rootfs": m_timg.group(6),
        }
        if len(set(comp_slots.values())) != 1:
            errors.append(f"compressed image size mismatch across README: {comp_slots}")

        bin_amd64 = {
            "README How It Works": m_how.group(2),
            "README Footprint binary": m_tbin.group(2),
        }
        if len(set(bin_amd64.values())) != 1:
            errors.append(f"amd64 binary size mismatch across README: {bin_amd64}")

        bin_arm64 = {
            "README How It Works": m_how.group(4),
            "README Footprint binary": m_tbin.group(4),
        }
        if len(set(bin_arm64.values())) != 1:
            errors.append(f"arm64 binary size mismatch across README: {bin_arm64}")

    # 3. Check CHANGELOG.md structure
    if not CHANGELOG_FILE.exists():
        errors.append("CHANGELOG.md is missing")
    else:
        ctext = CHANGELOG_FILE.read_text(encoding="utf-8")
        order, sections = parse_changelog_sections(ctext)
        if not order:
            errors.append("CHANGELOG.md: no '## vX.Y.Z' release sections found")
        seen: set[str] = set()
        for v in order:
            try:
                parse_semver(v)
            except ValueError as exc:
                errors.append(f"CHANGELOG.md: invalid heading '## v{v}': {exc}")
            if v in seen:
                errors.append(f"CHANGELOG.md: duplicate heading '## v{v}'")
            seen.add(v)
            if not sections.get(v):
                errors.append(f"CHANGELOG.md: empty section '## v{v}'")
            elif PLACEHOLDER_RE.search(sections[v]):
                errors.append(f"CHANGELOG.md: unfinished TODO placeholder in '## v{v}'")

    if errors:
        for err in errors:
            print(f"::error::{err}", file=sys.stderr)
        return 1
    print("Release metadata check passed (version.blood, README.md, badge-image.svg, CHANGELOG.md).")
    return 0


def cmd_extract_notes(ver_raw: str, out_path: str | None, require: bool, repo: str | None) -> int:
    parse_semver(ver_raw)
    ver = ver_raw.lstrip("v")
    if not CHANGELOG_FILE.exists():
        if require:
            print("::error::CHANGELOG.md is missing", file=sys.stderr)
            return 1
        return 0

    _, sections = parse_changelog_sections(CHANGELOG_FILE.read_text(encoding="utf-8"))
    body = sections.get(ver, "").strip()
    if not body:
        if require:
            print(f"::error::CHANGELOG.md has no release notes section '## v{ver}'", file=sys.stderr)
            return 1
        return 0

    if PLACEHOLDER_RE.search(body):
        print(f"::error::CHANGELOG.md section '## v{ver}' still contains a TODO placeholder", file=sys.stderr)
        return 1

    if repo and "**Full Changelog**:" not in body:
        prev = previous_stable_tag(ver)
        if prev:
            body += f"\n\n**Full Changelog**: https://github.com/{repo}/compare/{prev}...v{ver}"
        else:
            body += f"\n\n**Full Changelog**: https://github.com/{repo}/commits/v{ver}"

    if out_path:
        Path(out_path).write_text(body + "\n", encoding="utf-8", newline="\n")
    else:
        print(body)
    return 0


def cmd_is_latest(ver_raw: str) -> int:
    maj, mn, pat, pre = parse_semver(ver_raw)
    if pre is not None:
        print("false")
        return 0
    target = (maj, mn, pat)
    for tag in git_tags():
        try:
            tmaj, tmn, tpat, tpre = parse_semver(tag)
        except ValueError:
            continue
        if tpre is not None:
            continue
        if (tmaj, tmn, tpat) > target:
            print("false")
            return 0
    print("true")
    return 0


def cmd_prepare(ver_raw: str, no_sizes: bool) -> int:
    parse_semver(ver_raw)
    ver = ver_raw.lstrip("v")

    update_version_file(ver)
    print(f"Updated {VERSION_FILE.relative_to(ROOT)} for {ver}")

    if not no_sizes:
        missing = [p for p in (AMD64_BIN, ARM64_BIN, CA_FILE) if not p.exists()]
        if missing:
            rel = ", ".join(str(p.relative_to(ROOT)) for p in missing)
            print(
                f"error: missing build artifact(s): {rel}\n"
                f"Run `bash blood/build.sh all` first, or pass --no-sizes to skip README/badge size updates.",
                file=sys.stderr,
            )
            return 1
        ca_size = CA_FILE.stat().st_size
        amd64_size = AMD64_BIN.stat().st_size
        arm64_size = ARM64_BIN.stat().st_size
        amd64_bin = fmt_mib(amd64_size)
        arm64_bin = fmt_mib(arm64_size)
        amd64_img = fmt_mib(amd64_size + ca_size)
        arm64_img = fmt_mib(arm64_size + ca_size)
        compressed = measure_compressed_mib(AMD64_BIN, CA_FILE)
        update_sizes(amd64_img, arm64_img, amd64_bin, arm64_bin, compressed)
        print(
            f"Updated README.md and docs/assets/badge-image.svg: "
            f"image {amd64_img}/{arm64_img} MiB (~{compressed} MiB compressed), "
            f"binary {amd64_bin}/{arm64_bin} MiB"
        )

    created = scaffold_changelog(ver)
    if created:
        print(f"Added draft section '## v{ver}' to CHANGELOG.md — replace the TODO draft before committing.")
    else:
        print(f"CHANGELOG.md already has '## v{ver}' (left untouched).")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Prepare and validate DDD releases.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("version", nargs="?", help="Version to prepare (e.g. 0.1.2 or v0.1.2)")
    group.add_argument("--check", action="store_true", help="Verify version, README/SVG sizes, and CHANGELOG.md")
    group.add_argument("--extract-notes", metavar="VERSION", help="Extract release notes for VERSION from CHANGELOG.md")
    group.add_argument("--is-latest", metavar="VERSION", help="Print true if VERSION is the newest stable SemVer")

    parser.add_argument("--no-sizes", action="store_true", help="Skip updating README/badge binary and image sizes")
    parser.add_argument("--out", help="Output file path for --extract-notes")
    parser.add_argument("--require", action="store_true", help="Fail if --extract-notes finds no section")
    parser.add_argument("--repo", help="GitHub owner/repo for auto-appending Full Changelog link")

    args = parser.parse_args()
    if args.check:
        return cmd_check()
    if args.extract_notes:
        return cmd_extract_notes(args.extract_notes, args.out, args.require, args.repo)
    if args.is_latest:
        return cmd_is_latest(args.is_latest)
    return cmd_prepare(args.version, args.no_sizes)


if __name__ == "__main__":
    sys.exit(main())
