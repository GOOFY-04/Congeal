// SPDX-License-Identifier: LGPL-3.0-or-later
// Extract a pinned crate in OUT_DIR without modifying Cargo's shared checkout.
use std::{env, fs, path::PathBuf, process::Command};

const PIN: &str = "be289d6d80ebe0f837402283ef1805ba4ab09677";
pub fn extract(name: &str, tree: &str) -> PathBuf {
    println!("cargo:rerun-if-changed=../pinned.rs");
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
                    .args(["rev-parse", &format!("{PIN}:crates/{name}/src")])
                    .output()
                    .is_ok_and(|o| {
                        o.status.success() && String::from_utf8_lossy(&o.stdout).trim() == tree
                    })
        })
        .expect("Expected the locked metal2vulkan revision in Cargo's Git database");
    let out = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    let tar = out.join("upstream.tar");
    assert!(Command::new("git")
        .arg("-C")
        .arg(db)
        .args(["archive", "--format=tar", "--prefix=src/", "-o"])
        .arg(&tar)
        .arg(tree)
        .status()
        .unwrap()
        .success());
    assert!(Command::new("tar")
        .current_dir(&out)
        .args(["-xf", "upstream.tar"])
        .status()
        .unwrap()
        .success());
    fs::remove_file(tar).unwrap();
    out.join("src")
}
