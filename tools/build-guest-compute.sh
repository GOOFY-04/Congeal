#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")/.."
mkdir -p target/guest-compute
clang -target arm64-apple-macos13 -ffreestanding -fblocks -fno-objc-exceptions -fno-stack-protector \
    -O2 -Wall -Wextra -Werror -c tests/guest_compute.m -o target/guest-compute/guest.o
lld -flavor darwin -arch arm64 -platform_version macos 13.0 13.0 -fixup_chains \
    -undefined dynamic_lookup -o target/guest-compute/ComputeGuest target/guest-compute/guest.o

# An independent CLI companion. Load its legacy fixups, then execute a
# chained-fixup worker. The default entry stays usable without --cli.
app='target/guest-compute/Compute Demo.app/Contents'
mkdir -p "$app/MacOS" "$app/Resources"
cat > "$app/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict>
    <key>CFBundleExecutable</key><string>Compute Demo</string>
    <key>CFBundleIdentifier</key><string>example.congeal.compute</string>
</dict></plist>
PLIST
clang -target arm64-apple-macos13 -ffreestanding -fno-stack-protector \
    -O2 -Wall -Wextra -Werror -c tests/guest_launcher.c -o target/guest-compute/parent.o
lld -flavor darwin -arch arm64 -platform_version macos 13.0 13.0 -no_fixup_chains \
    -undefined dynamic_lookup -o "$app/Resources/computedemo" target/guest-compute/parent.o
cp target/guest-compute/ComputeGuest "$app/Resources/ComputeGuest"
printf '\000\003\005\021' > "$app/Resources/probe.bin"
cp target/guest-compute/ComputeGuest "$app/MacOS/Compute Demo"

# A second independent executable exercises NSApplication and MTKView delegates.
clang -target arm64-apple-macos13 -ffreestanding -fno-objc-exceptions -fno-stack-protector \
    -O2 -Wall -Wextra -Werror -c tests/guest_mtk.m -o target/guest-compute/view.o
lld -flavor darwin -arch arm64 -platform_version macos 13.0 13.0 -fixup_chains \
    -undefined dynamic_lookup -o target/guest-compute/ViewGuest target/guest-compute/view.o
