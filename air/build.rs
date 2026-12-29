// SPDX-License-Identifier: LGPL-3.0-or-later
// Adapt the pinned front end in OUT_DIR without modifying Cargo's shared checkout.
use std::fs;

#[path = "../pinned.rs"]
mod pinned;

const TREE: &str = "ff361764445b8eabfe10a71897f6d01b793fd1ae";

fn main() {
    println!("cargo:rerun-if-changed=src/handle_select.rs");
    println!("cargo:rerun-if-changed=src/handle_joins.rs");
    println!("cargo:rerun-if-changed=src/local_tables.rs");
    println!("cargo:rerun-if-changed=build.rs");
    let src = pinned::extract("metal2vulkan-air", TREE);
    // include! accepts outer module attributes, but not inner crate attributes.
    let lib = src.join("lib.rs");
    let raw = fs::read_to_string(&lib).unwrap();
    let start = raw.find("#[cfg_attr(").expect("crate header");
    fs::write(lib, &raw[start..]).unwrap();
    // MSL 3.0 emits a weak float compare-exchange with a thread-local
    // expected operand. Keep the signature, memory order and scope checks.
    let atomics = src.join("intrinsics/atomic.rs");
    let source = fs::read_to_string(&atomics).unwrap();
    let anchor = "| AtomicOp::Store => true,";
    assert_eq!(source.matches(anchor).count(), 1);
    fs::write(
        atomics,
        source.replace(anchor, "| AtomicOp::Store | AtomicOp::CmpXchgWeak => true,"),
    )
    .unwrap();
    // Metal 3.1 also returns BF16 matrix fragments. The existing lowering
    // checks each argument, computes mixed products in FP32 and narrows
    // the final fragment to the declared result type.
    let matrix = src.join("intrinsics/matrix.rs");
    let source = fs::read_to_string(&matrix).unwrap();
    let anchor = "matches!(result, MatElem::F16 | MatElem::F32)";
    assert_eq!(source.matches(anchor).count(), 1);
    fs::write(
        matrix,
        source.replace(
            anchor,
            "matches!(result, MatElem::F16 | MatElem::F32 | MatElem::BF16)",
        ),
    )
    .unwrap();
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
