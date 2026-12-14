// SPDX-License-Identifier: LGPL-3.0-or-later
// Adapt the pinned front end in OUT_DIR without modifying Cargo's shared checkout.
use std::{env, fs, path::PathBuf, process::Command};

const PIN: &str = "be289d6d80ebe0f837402283ef1805ba4ab09677";
const TREE: &str = "ff361764445b8eabfe10a71897f6d01b793fd1ae";

fn main() {
    println!("cargo:rerun-if-changed=src/handle_select.rs");
    println!("cargo:rerun-if-changed=src/handle_joins.rs");
    println!("cargo:rerun-if-changed=src/local_tables.rs");
    println!("cargo:rerun-if-changed=build.rs");
    println!("cargo:rerun-if-changed=../Cargo.toml");
    // Cargo has fetched this Git source before building the translator and runtime.
    // Read the exact committed tree, even if a local checkout has edits.
    let home = env::var_os("CARGO_HOME")
        .map(PathBuf::from)
        .unwrap_or_else(|| {
            PathBuf::from(
                env::var_os("USERPROFILE")
                    .or_else(|| env::var_os("HOME"))
                    .expect("home"),
            )
            .join(".cargo")
        });
    let db = fs::read_dir(home.join("git/db"))
        .expect("Cargo Git sources missing")
        .flatten()
        .map(|e| e.path())
        .find(|p| {
            p.file_name()
                .is_some_and(|n| n.to_string_lossy().starts_with("metal2vulkan-"))
                && Command::new("git")
                    .arg("-C")
                    .arg(p)
                    .args(["rev-parse", &format!("{PIN}:crates/metal2vulkan-air/src")])
                    .output()
                    .is_ok_and(|o| {
                        o.status.success() && String::from_utf8_lossy(&o.stdout).trim() == TREE
                    })
        })
        .expect("Expected the locked metal2vulkan revision in Cargo's Git database");
    let out = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    let tar = out.join("air.tar");
    assert!(Command::new("git")
        .arg("-C")
        .arg(db)
        .args(["archive", "--format=tar", "--prefix=src/", "-o"])
        .arg(&tar)
        .arg(TREE)
        .status()
        .unwrap()
        .success());
    assert!(Command::new("tar")
        .current_dir(&out)
        .args(["-xf", "air.tar"])
        .status()
        .unwrap()
        .success());
    fs::remove_file(tar).unwrap();
    let src = out.join("src");
    // include! accepts outer module attributes, but not inner crate attributes.
    let lib = src.join("lib.rs");
    let raw = fs::read_to_string(&lib).unwrap();
    let start = raw.find("#[cfg_attr(").expect("crate header");
    fs::write(lib, &raw[start..]).unwrap();
    let canon = src.join("canon/mod.rs");
    let raw = fs::read_to_string(&canon).unwrap();
    let entry = "    let (forwarded, changed) = forward::forward(body, &parts, &params, m)?;";
    assert_eq!(raw.matches(entry).count(), 1);
    let hook = "    let body = handle_select::promote(body, &parts, ep, &abi.static_samplers, &params, m)?;
    let (body, promoted) = local_tables::promote(body, &mut parts, ep, &params, m)?;";
    fs::write(
        canon,
        raw.replace(
            "mod forward;",
            "mod forward;\nmod handle_select;\nmod local_tables;",
        )
        .replace(
            entry,
            &format!("{hook}\n{entry}\n    let changed = changed || promoted;"),
        ),
    )
    .unwrap();
    fs::copy("src/handle_select.rs", src.join("canon/handle_select.rs")).unwrap();
    fs::copy("src/local_tables.rs", src.join("canon/local_tables.rs")).unwrap();
    let forward = src.join("canon/forward.rs");
    let raw = fs::read_to_string(&forward).unwrap();
    let at = "let (store, val) = w.store?;";
    assert_eq!(raw.matches(at).count(), 1);
    // Preserve the upstream byte ownership, exact-width and dominance checks.
    fs::write(forward, raw.replace(at, &format!(
        "{at}\n                let val = super::local_tables::stored(cx.body, cx.parts, cx.params, val, ty);"
    ))).unwrap();
}
