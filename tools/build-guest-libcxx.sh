#!/usr/bin/env bash
# Build a guest-only ARM64 libc++ from the upstream LLVM runtimes. Run on
# Linux or WSL with clang, clang++, lld, curl, xz, tar, sed and sha256sum.
set -euo pipefail
export LC_ALL=C
root=$(cd -- "$(dirname -- "$0")/.." && pwd)
dest=${1:-"$root/pebble-lab/build/libc++.1.dylib"}
cache=${CONGEAL_SOURCES:-"$root/target/guest-sources"}
jobs=${JOBS:-4}
[[ $jobs =~ ^[1-9][0-9]?$ ]] || exit 2
[[ $dest = /* ]] || dest="$PWD/$dest"
mkdir -p -- "$(dirname -- "$dest")" "$cache"
cache=$(cd -- "$cache" && pwd)
work=$(mktemp -d /tmp/congeal-cxx.XXXXXXXX)
trap 'rm -rf -- "$work"' EXIT
cd "$work"

fetch() {
    local name=$1 digest=$2 url=$3
    if [[ ! -f "$cache/$name" ]]; then
        curl --proto '=https' --proto-redir '=https' -fsSL --retry 3 -o "$work/download" "$url"
        echo "$digest  $work/download" | sha256sum --check --status
        mv -- "$work/download" "$cache/$name"
    fi
    echo "$digest  $cache/$name" | sha256sum --check --status || {
        echo "Digest mismatch for $name" >&2
        exit 1
    }
}

scion=86d31e817577e3e647cac49eb7182cf762bd4fc0
fetch upstream.tgz 8d43160ed22fdce370b9e8595348fe8e48aed7ce0d4a6422234484946f8a3931 \
    "https://codeload.github.com/inigo99/scion/tar.gz/$scion"
tar xzf "$cache/upstream.tgz" --strip-components=1 "scion-$scion/src/build_rt.sh" \
    "scion-$scion/sdk/darwin" "scion-$scion/sdk/libcxx-config"
echo '66f1b7aab2a0519404d8e21d211cacb696a6daf8fac65ee38000cc6bd5aa4402  src/build_rt.sh' | sha256sum -c
runtime() {
    local archive="$1-18.1.8.src.tar.xz" target="deps/llvm-runtimes/$1"
    fetch "$archive" "$2" "https://github.com/llvm/llvm-project/releases/download/llvmorg-18.1.8/$archive"
    mkdir -p -- "$target"
    tar xJf "$cache/$archive" --strip-components=1 -C "$target"
}
runtime libcxx bdecf90be0072bc720fd5c9c8ab061cdb197edd0c8ad3e170dc3e6bfaa49f388
runtime libcxxabi 256c30d724eeb72713bc08ae1692f53aaf4ebe8a1d662c92bf59e69d6c53dce9
runtime libunwind c31577d16978b0da0e472ef751f74893a5b459a7ea4a383b75f7ab93cf1e6877

# Use upstream's source list and target flags. Limit concurrent compiler
# processes and build only ARM64. Never execute a cached object file.
sed -e 's/^for a in x86_64 arm64;/for a in arm64;/' \
    -e 's| -isysroot | -ffile-prefix-map="$GUEST_BUILD_ROOT"=/guest-src -isysroot |' \
    -e 's/^  *cc1 /    while [ "$(jobs -pr | wc -l)" -ge "$JOBS" ]; do wait -n; done; cc1 /' \
    src/build_rt.sh > src/arm64.sh
unset DEPS
JOBS="$jobs" GUEST_BUILD_ROOT="$work" bash src/arm64.sh
objects=(out/rt/arm64/{cxx,cxxabi,unwind}/*.o)
[[ ${#objects[@]} == 76 ]] || { echo "Expected 76 LLVM runtime objects" >&2; exit 1; }
lld -flavor darwin -dylib -arch arm64 -platform_version macos 13.0 13.0 \
    -fixup_chains -install_name /usr/lib/libc++.1.dylib -o libc++.1.dylib \
    "${objects[@]}" -undefined dynamic_lookup
sha256sum libc++.1.dylib
install -m 0644 libc++.1.dylib "$dest"
