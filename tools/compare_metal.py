"""Compare native Apple Metal with Congeal's Vulkan backend on matching inputs."""

import argparse
import concurrent.futures
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"
FILES = ("dual_fixture.h", "dual_native.m", "handle_joins.metal", "indirect.metal", "dual_views.metal")
XCODE_LIB = "indirect-3.0-fast.metallib"
XCODE_DIGEST = "b84603cddaff809b135dda3beb7888b9ea741342aa370a44c5046f6ce1aa77c9"
# SSH runs one fixed command. Only the approved fixture files cross the network.
NATIVE = r"""
set -eu
umask 077
d=$(mktemp -d -t congeal)
trap 'cd / && rm -f -- "$d"/{dual_fixture.h,dual_native.m,handle_joins.metal,indirect.metal,dual_views.metal,indirect-3.0-fast.metallib,probe} && rmdir -- "$d"' EXIT
trap 'exit 1' HUP INT TERM
cd "$d"
test "$(uname -m)" = arm64
tar -xf -
xcrun clang -O2 -fobjc-arc -framework Metal -framework Foundation dual_native.m -o probe
./probe "$@"
"""


def xcode_library(directory, manifest_sha, source):
    """Trust the supplied manifest digest. Only one known filename can be transferred."""
    raw = (directory / "manifest.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != manifest_sha:
        raise RuntimeError("Xcode manifest digest mismatch")
    manifest = json.loads(raw)
    rows = [row for row in manifest["libraries"] if row["file"] == XCODE_LIB]
    if (
        manifest["schema"] != 1
        or len(rows) != 1
        or rows[0]["source"] != "tests/indirect.metal"
        or rows[0]["version"] != "3.0"
        or rows[0]["fastMath"] is not True
        or rows[0]["sha256"] != hashlib.sha256(source).hexdigest()
    ):
        raise RuntimeError("Xcode library does not match the fixture")
    content = (directory / XCODE_LIB).read_bytes()
    if not content.startswith(b"MTLB") or hashlib.sha256(content).hexdigest() != rows[0]["librarySha256"]:
        raise RuntimeError("Xcode metallib digest mismatch")
    return content


def native(host, files, mode, timeout):
    if mode not in ("core", "all", "paired", "extended") or set(files) - {*FILES, XCODE_LIB}:
        raise RuntimeError("Unknown native probe configuration")
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w") as tar:
        for name, content in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    cmd = [
        "ssh",
        "-T",
        "-C",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "ConnectTimeout=15",
        "-o",
        "ClearAllForwardings=yes",
        "-o",
        "ForwardAgent=no",
        "--",
        host,
        "bash -c " + shlex.quote(NATIVE) + " congeal " + mode,
    ]
    if XCODE_LIB in files:
        cmd[-1] += " " + XCODE_LIB
    p = subprocess.run(cmd, input=archive.getvalue(), capture_output=True, timeout=timeout)
    if p.returncode:
        stage = re.search(rb"(?m)^FAIL ([a-z-]+)$", p.stderr)
        where = (
            stage[1].decode()
            if stage
            else ("SSH connection" if p.returncode == 255 else "build or execution")
        )
        raise RuntimeError(f"Native {where} failed (exit {p.returncode})")
    match = re.search(rb"(?m)^GPU (Apple [A-Za-z0-9 ]+)$", p.stderr)
    if not match:
        raise RuntimeError("Expected an Apple Silicon GPU")
    return match[1].decode(), p.stdout


def vulkan(dll, gpu, files, mode, timeout, *, archived=False):
    # Build and load a copy so concurrent SDK updates never contend with the loader.
    with tempfile.TemporaryDirectory(dir=ROOT / "target") as folder:
        tmp = Path(folder)
        for name, data in files.items():
            (tmp / name).write_bytes(data)
        image = tmp / "reverse_molten.dll"
        shutil.copyfile(dll, image)
        binary_sha = hashlib.sha256(image.read_bytes()).hexdigest()
        cmd = [
            "g++",
            "-std=c++17",
            "-Wall",
            "-Wextra",
            "-O2",
            "-static",
            "-I",
            str(ROOT / "include"),
            "dual_vulkan.cpp",
            "reverse_molten.dll",
            "-o",
            "probe.exe",
        ]
        if mode == "core":
            cmd.insert(1, "-DCORE_ONLY")
        p = subprocess.run(cmd, cwd=tmp, capture_output=True, timeout=timeout)
        if p.returncode:
            raise RuntimeError("MinGW build failed. Check headers and DLL exports match the selected tests.")
        cmd = [str(tmp / "probe.exe"), gpu]
        if archived:
            cmd.append("--archive")
        elif XCODE_LIB in files:
            cmd.append(XCODE_LIB)
        p = subprocess.run(cmd, cwd=tmp, capture_output=True, timeout=timeout)
        if p.returncode:
            stage = re.search(rb"(?m)^FAIL ([a-z-]+)\r?$", p.stderr)
            where = stage[1].decode() if stage else "execution"
            raise RuntimeError(f"Vulkan {where} failed (exit {p.returncode})")
        match = re.search(rb"(?m)^GPU ([a-zA-Z0-9 ()._+\-]+)\r?$", p.stderr)
        if not match:
            raise RuntimeError("Expected a named Vulkan GPU")
        return match[1].decode(), p.stdout, binary_sha


def expected(version, mode):
    """Construct independent per-lane and per-pixel oracles, in wire order."""
    cases = {
        "nested": [5] * 4 + [4] * 4 + [5] * 4 + [0, 1, 2, 3],
        "two_arrays": [slot for other in range(4, 8) for slot in [other] * 4 + [0, 1, 2, 3]],
        "local_table": [1] * 4 + [2, 0, 3, 1] + [0] * 4 + [2, 0, 3, 1],
    }
    for name, slots in cases.items():
        for sampler, weight in (("nearest", 1), ("linear", 0.5)):
            pixels = b"".join(struct.pack("<4f", slot, weight, (slot + 1) * weight, 1) for slot in slots)
            yield name + "." + sampler, "float4", pixels
    black, white = b"\0\0\0\xff", b"\xff" * 4
    border = black * (1920 * 40)
    center = black * 460 + white * 1000 + black * 460
    yield "indirect.1080p", "BGRA8", border + center * 1000 + border
    yield "indirect.msl", "uint32", struct.pack("<I", version)
    if mode == "all":
        painted = b"".join(struct.pack("<4f", 1 + x + 2 * y, x, y, 1) for y in range(2) for x in range(2))
        yield "attachment.view", "float4", struct.pack("<4f", 0.625, 0.75, 0.125, 1) * 4
        yield "attachment.adjacent_slice", "float4", struct.pack("<16f", *range(11, 27))
        yield "attachment.adjacent_mip", "float4", struct.pack("<4f", *range(31, 35))
        yield "views.parent", "float4", painted
        yield "views.adjacent_slice", "float4", struct.pack("<16f", *range(11, 27))
        yield "views.adjacent_mip", "float4", struct.pack("<4f", *range(31, 35))
        yield "views.after_release", "float4", struct.pack("<4f", *range(41, 45)) + painted[16:]
        yield "views.heap_render", "float4", struct.pack("<4f", 0.75, 0.5, 0.25, 1) * 4
        yield "views.heap_release", "float4", struct.pack("<4f", 0.125, 0.5, 0.25, 1) * 4


def unpack(data, versions, mode):
    pos = 0
    for version in versions:
        for name, kind, oracle in expected(version, mode):
            block = data[pos : pos + len(oracle)]
            if len(block) != len(oracle):
                raise RuntimeError(f"Short GPU readback at MSL {version} {name}")
            pos += len(oracle)
            yield version, name, kind, block, oracle
    if pos != len(data):
        raise RuntimeError("Unexpected bytes after GPU readback")


def compare(label, kind, actual, oracle):
    size = 16 if kind == "float4" else 4
    summary = dict(
        check=label,
        unit=kind,
        count=len(actual) // size,
        sha256=hashlib.sha256(actual).hexdigest(),
        mismatches=0,
    )
    if actual == oracle:
        return summary
    # On failures report the first differing pixel or lane and count all differences.
    for i in range(0, len(actual), size):
        a, b = actual[i : i + size], oracle[i : i + size]
        if a != b:
            if not summary["mismatches"]:
                first = dict(index=i // size, got=a.hex(), expected=b.hex())
                if kind == "BGRA8":
                    first.update(x=(i // size) % 1920, y=(i // size) // 1920)
                summary["first"] = first
            summary["mismatches"] += 1
    return summary


def evaluate(mac, windows, mode, xcode=False):
    results, reference = [], {}
    if xcode:
        # Each probe appends one frame and its GPU-written language marker.
        n = 1920 * 1080 * 4 + 4
        if min(len(mac), len(windows)) < n:
            raise RuntimeError("Short Xcode readback")
        mac, a = mac[:-n], mac[-n:]
        windows, b = windows[:-n], windows[-n:]
        for name, kind, oracle in expected(300, "core"):
            if not name.startswith("indirect."):
                continue
            size = len(oracle)
            results.append(compare(f"mac.xcode300.{name}", kind, a[:size], oracle))
            results.append(compare(f"windows.xcode300.{name}", kind, b[:size], oracle))
            results.append(compare(f"windows-mac.xcode300.{name}", kind, b[:size], a[:size]))
            a, b = a[size:], b[size:]
    for version, name, kind, data, oracle in unpack(mac, [230, 300], mode):
        results.append(compare(f"mac.{version}.{name}", kind, data, oracle))
        reference[version, name] = data
    for version, name, kind, data, oracle in unpack(windows, [230], mode):
        results.append(compare(f"windows.{version}.{name}", kind, data, oracle))
        if name == "indirect.msl":
            # The two native compiler dialects have different expected version words.
            continue
        for dialect in (230, 300):
            results.append(
                compare(f"windows.{version}-mac.{dialect}.{name}", kind, data, reference[dialect, name])
            )
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=os.getenv("CONGEAL_MAC"), help="Trusted OpenSSH host alias")
    parser.add_argument("--gpu", default="RTX 4060", help="Vulkan adapter name substring")
    parser.add_argument("--dll", type=Path, default=ROOT / "dist/bin/reverse_molten.dll")
    parser.add_argument("--core", action="store_true", help="Only handle selection and indirect draws")
    parser.add_argument(
        "--xcode-3", type=Path, help="Additionally load one trusted Xcode metallib on both GPUs"
    )
    parser.add_argument("--manifest-sha256", default=XCODE_DIGEST, help="Trusted digest for --xcode-3")
    parser.add_argument("--timeout", type=int, default=180, help="Seconds per compiler or probe")
    args = parser.parse_args()
    if not args.host or args.host.startswith("-") or any(c.isspace() for c in args.host):
        parser.error("Set CONGEAL_MAC or pass a trusted SSH host alias via --host")
    if args.timeout <= 0 or not args.gpu:
        parser.error("Set a positive timeout and a non-empty GPU name")
    mode = "core" if args.core else "all"
    out = ROOT / "target" / "differential"
    out.mkdir(parents=True, exist_ok=True)
    report = dict(passed=False, mode=mode)
    result_file = out / (mode + ("-xcode3" if args.xcode_3 else "") + ".json")
    try:
        files = {name: (TESTS / name).read_bytes() for name in FILES}
        if args.xcode_3:
            files[XCODE_LIB] = xcode_library(args.xcode_3, args.manifest_sha256, files["indirect.metal"])
            report["xcode_manifest_sha256"] = args.manifest_sha256
        local_files = {**files, "dual_vulkan.cpp": (TESTS / "dual_vulkan.cpp").read_bytes()}
        report["sources"] = {name: hashlib.sha256(data).hexdigest() for name, data in local_files.items()}
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            remote = pool.submit(native, args.host, files, mode, args.timeout)
            local = pool.submit(vulkan, args.dll, args.gpu, local_files, mode, args.timeout)
            report["mac"], mac = remote.result()
            report["windows"], windows, report["dll_sha256"] = local.result()
        print(f"Metal {report['mac']} (MSL 2.3/3.0) and Vulkan {report['windows']} (MSL 2.3)")
        if args.xcode_3:
            print("Additional shared Xcode library (MSL 3.0) on both GPUs")
        checks = report["checks"] = evaluate(mac, windows, mode, bool(args.xcode_3))
        for check in checks:
            if check["mismatches"]:
                print("FAIL", check["check"], check["mismatches"], check["first"])
        report["passed"] = not any(check["mismatches"] for check in checks)
        print("PASS" if report["passed"] else "FAIL", f"{len(checks)} checks ({mode})")
    except (OSError, subprocess.TimeoutExpired, RuntimeError, ValueError, KeyError, TypeError) as e:
        # Tool diagnostics can contain local paths and SSH account details.
        report["error"] = str(e) if isinstance(e, RuntimeError) else type(e).__name__
        print("FAIL", report["error"], file=sys.stderr)
    with tempfile.NamedTemporaryFile("w", encoding="utf8", dir=out, delete=False) as tmp:
        json.dump(report, tmp, indent=2)
        tmp.write("\n")
    os.replace(tmp.name, result_file)
    print(f"Report: target/differential/{result_file.name}")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
