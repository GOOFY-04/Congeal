// SPDX-License-Identifier: LGPL-3.0-or-later
// Extract a pinned crate in OUT_DIR without modifying Cargo's shared checkout.
use std::{env, fs, path::PathBuf, process::Command};

const PIN: &str = "be289d6d80ebe0f837402283ef1805ba4ab09677";
pub fn extract(name: &str, tree: &str) -> PathBuf {
    println!("cargo:rerun-if-changed=../pinned.rs");
    println!("cargo:rerun-if-changed=../Cargo.toml");
    // All three product crates are patched. The locked upstream build helper
    // keeps their common Git revision available on clean and offline builds.
    // Read committed objects only, even when the checkout has local changes.
    let db = metal2vulkan_devtools::workspace_dir();
    let actual = Command::new("git")
        .arg("-C")
        .arg(&db)
        .args(["rev-parse", "--verify", &format!("{PIN}:crates/{name}/src")])
        .output()
        .expect("resolve pinned upstream source");
    assert!(
        actual.status.success(),
        "missing upstream revision for {name}"
    );
    assert_eq!(
        String::from_utf8_lossy(&actual.stdout).trim(),
        tree,
        "source tree for {name}"
    );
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
