#!/usr/bin/env bash
set -euo pipefail

# Build DDD v0.1 on native Linux ext4 (/tmp/blood-ddd-v01) for fast incremental builds
#
#   build.sh check | test          typecheck, unit tests (not as root: one of them needs a folder that it may not write to)
#   build.sh build                 bin/amd64/ddd, for this computer
#   build.sh build-arm64           bin/arm64/ddd, for a Raspberry Pi and other 64-bit ARM computers
#   build.sh all                   all of these
#
# Needs Linux, git, curl, python3, tar with xz, clang with lld, and Blood 0.0.30. Other places for them:
#   BLOOD                          the compiler; otherwise ~/.blood/toolchains/v0.0.30/blood, or the one in PATH
#   BLOOD_CC                       a program that links as `clang -fuse-ld=lld` does
#   BLOOD_MUSL_SYSROOT             a folder with musl's usr/lib and usr/include; otherwise Debian's is downloaded
#   DDD_BUILD_DIR                  where the work is done; on WSL, not a drive of Windows
#   DDD_VERSION                    optional release version override (e.g. 0.1.1 or v0.1.1); defaults to src/version.blood
SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BUILD_DIR="${DDD_BUILD_DIR:-/tmp/blood-ddd-v01}"

fail() { echo "build.sh: $*" >&2; exit 1; }

# The version that package.lock belongs to
WANTED="0.0.30"
if [[ -z "${BLOOD:-}" ]]; then
    BLOOD="$HOME/.blood/toolchains/v$WANTED/blood"
    [[ -x "$BLOOD" ]] || BLOOD="$(command -v blood || true)"
fi
[[ -n "$BLOOD" && -x "$BLOOD" ]] || fail "Blood $WANTED was not found. Install it with: blood toolchain install $WANTED"

mkdir -p "$BUILD_DIR/src"
if [[ -z "${BLOOD_CC:-}" ]]; then
    BLOOD_CC="/tmp/blood-cc/cc-lld"
    if [[ ! -x "$BLOOD_CC" ]]; then
        clang="$(command -v clang || true)"; lld="$(command -v ld.lld || true)"
        [[ -n "$clang" && -n "$lld" ]] || fail "clang and ld.lld were not found. Install them, or set BLOOD_CC"
        BLOOD_CC="$BUILD_DIR/cc-lld"
        printf '#!/bin/sh\nexec %s -fuse-ld=%s "$@"\n' "$clang" "$lld" > "$BLOOD_CC"
        chmod +x "$BLOOD_CC"
    fi
fi
export BLOOD_CC
export BLOOD_CPU="generic"

# A file that is gone from the sources must not be compiled.
for f in "$BUILD_DIR/src/"*.blood; do [[ -e "$SRC_DIR/src/$(basename "$f")" ]] || rm -f "$f"; done
cp -f "$SRC_DIR/package.blood" "$SRC_DIR/package.lock" "$BUILD_DIR/"
cp -f "$SRC_DIR/src/"*.blood "$BUILD_DIR/src/"

if [[ -n "${DDD_VERSION:-}" ]]; then
    ver="${DDD_VERSION#v}"
    [[ "$ver" =~ ^[0-9]+\.[0-9]+\.[0-9]+([+-][0-9A-Za-z.-]+)?$ ]] || fail "invalid DDD_VERSION: $DDD_VERSION"
    sed -i "s/^pub const VERSION: str = \".*\"/pub const VERSION: str = \"$ver\"/" "$BUILD_DIR/src/version.blood"
fi

cd "$BUILD_DIR"

# The TLS packages, exactly as in package.lock. Needs the internet once.
"$BLOOD" pkg fetch

MODE="${1:-all}"

if [[ "$MODE" == "check" || "$MODE" == "all" ]]; then
    echo "==> blood check"
    "$BLOOD" check
fi

if [[ "$MODE" == "test" || "$MODE" == "all" ]]; then
    echo "==> blood test"
    "$BLOOD" test
fi

# Compile for one architecture: build_for <docker name> <target>
build_for() {
    echo "==> blood build --release --opt 3 --target $2"
    "$BLOOD" build --release --opt 3 --target "$2" -o "$BUILD_DIR/ddd-$1"
    mkdir -p "$SRC_DIR/bin/$1"
    cp -f "$BUILD_DIR/ddd-$1" "$SRC_DIR/bin/$1/ddd"
    ls -lh "$SRC_DIR/bin/$1/ddd"
}

# Unpack one of Debian's packages: unpack_deb <into> <path in the pool> <sha256>
unpack_deb() {
    local tmp; tmp="$(mktemp -d)"
    curl -fsSL --retry 3 -o "$tmp/p.deb" "https://deb.debian.org/debian/pool/main/$2" \
        || curl -fsSL --retry 3 -o "$tmp/p.deb" "https://snapshot.debian.org/archive/debian/20261201T000000Z/pool/main/$2"
    echo "$3  $tmp/p.deb" | sha256sum -c --quiet
    # A .deb is an `ar` archive, which not every system has a tool for.
    python3 -I - "$tmp" <<'PY'
import sys
d, i = open(sys.argv[1] + "/p.deb", "rb").read(), 8
while i < len(d):
    name, size = d[i:i + 16].decode().strip().rstrip("/"), int(d[i + 48:i + 58])
    if name == "data.tar.xz":
        open(sys.argv[1] + "/data.tar.xz", "wb").write(d[i + 60:i + 60 + size])
    i += 60 + size + size % 2
PY
    tar xf "$tmp/data.tar.xz" -C "$1"
    rm -rf "$tmp"
}

# The C library for this computer
amd64_sysroot() {
    [[ -z "${BLOOD_MUSL_SYSROOT:-}" ]] || return 0
    BLOOD_MUSL_SYSROOT="/tmp/blood-musl-sysroot"
    if [[ ! -e "$BLOOD_MUSL_SYSROOT/usr/lib/x86_64-linux-musl/libc.a" ]]; then
        mkdir -p "$BLOOD_MUSL_SYSROOT"
        unpack_deb "$BLOOD_MUSL_SYSROOT" "m/musl/musl-dev_1.2.5-3.1~deb13u1_amd64.deb" a3f7d47e452129bb65aae201d6c115abf4d5d3efb136b38b7c6b4fa03ec065e9
    fi
}

# Blood compiles for ARM by itself. Linking needs a C library and libgcc for ARM, and a clang that does not add those of
# this computer, as the wrapped one of Nix does.
arm64_toolchain() {
    ARM_ROOT="/tmp/blood-musl-sysroot-arm64"
    if [[ ! -e "$ARM_ROOT/.complete" ]]; then
        rm -rf "$ARM_ROOT" && mkdir -p "$ARM_ROOT"
        unpack_deb "$ARM_ROOT" "m/musl/musl-dev_1.2.5-3.1~deb13u1_arm64.deb" 384ea029e3694baac696d3993d93246f9a4b3741c493697e1ceb7256d8820748
        unpack_deb "$ARM_ROOT" "g/gcc-14/libgcc-14-dev_14.2.0-19_arm64.deb" 64b8ebc7182a69aa9525df6eab5e7eb849b947e350d821549f8a8a3e9b19e5ba
        touch "$ARM_ROOT/.complete"
    fi
    local words clang lld gcc="$ARM_ROOT/usr/lib/gcc/aarch64-linux-gnu/14"
    read -r -a words <<< "$(grep -a '^exec ' "$BLOOD_CC" || true)"
    clang="${words[1]:-$(command -v clang || true)}"
    lld="${words[2]:-$(command -v ld.lld || true)}"
    lld="${lld#-fuse-ld=}"
    [[ -n "$clang" && -n "$lld" ]] || fail "clang and ld.lld were not found"
    local wrapped; wrapped="$(dirname "$(dirname "$clang")")/nix-support/orig-cc"
    if [[ -e "$wrapped" ]]; then clang="$(cat "$wrapped")/bin/clang"; fi
    printf '#!/bin/sh\nexec %s -fuse-ld=%s -B%s -L%s "$@"\n' "$clang" "$lld" "$gcc" "$gcc" > "$ARM_ROOT/cc"
    chmod +x "$ARM_ROOT/cc"
}

if [[ "$MODE" == "build" || "$MODE" == "all" ]]; then
    amd64_sysroot
    BLOOD_MUSL_SYSROOT="$BLOOD_MUSL_SYSROOT" build_for amd64 x86_64-unknown-linux-musl
fi

if [[ "$MODE" == "build-arm64" || "$MODE" == "all" ]]; then
    arm64_toolchain
    BLOOD_CC="$ARM_ROOT/cc" BLOOD_MUSL_SYSROOT="$ARM_ROOT" build_for arm64 aarch64-unknown-linux-musl
fi
