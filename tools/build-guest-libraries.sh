#!/usr/bin/env bash
# No SDK or macOS host required. Link actual Darwin load commands and imports.
set -euo pipefail
cd -- "$(dirname -- "$0")/.."
work=target/guest-libraries
app="$work/Library Demo.app/Contents"
libs="$app/Frameworks"
mkdir -p "$app/MacOS" "$libs/Plugin"
cat > "$app/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict>
    <key>CFBundleExecutable</key><string>Library Demo</string>
    <key>CFBundleIdentifier</key><string>example.congeal.library</string>
</dict></plist>
PLIST
for part in BASE HELPER LEFT RIGHT MAIN; do
    clang -target arm64-apple-macos13 -ffreestanding -fno-stack-protector -D"$part" \
        -O2 -Wall -Wextra -Werror -c tests/guest_libraries.c -o "$work/$part.o"
done
clang -target arm64-apple-macos13 -ffreestanding -fblocks -fno-objc-exceptions -fno-stack-protector -Dmain=guest_compute \
    -O2 -Wall -Wextra -Werror -c tests/guest_compute.m -o "$work/compute.o"
link=(lld -flavor darwin -arch arm64 -platform_version macos 13.0 13.0 -undefined dynamic_lookup)
"${link[@]}" -dylib -fixup_chains -install_name @rpath/base.dylib \
    -o "$libs/base.dylib" "$work/BASE.o" "$work/compute.o"
"${link[@]}" -dylib -no_fixup_chains -install_name @loader_path/helper.dylib \
    -o "$libs/Plugin/helper.dylib" "$work/HELPER.o" "$libs/base.dylib"
"${link[@]}" -dylib -fixup_chains -install_name @rpath/Plugin/left.dylib \
    -o "$libs/Plugin/left.dylib" "$work/LEFT.o" "$libs/Plugin/helper.dylib"
"${link[@]}" -dylib -fixup_chains -install_name @rpath/Plugin/right.dylib \
    -o "$libs/Plugin/right.dylib" "$work/RIGHT.o" "$libs/base.dylib"
"${link[@]}" -fixup_chains -rpath @executable_path/../Frameworks \
    -o "$app/MacOS/Library Demo" "$work/MAIN.o" "$libs/Plugin/left.dylib" "$libs/Plugin/right.dylib"
