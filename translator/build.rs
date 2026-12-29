// SPDX-License-Identifier: LGPL-3.0-or-later
// Changes to the metal2vulkan revision in ../pinned.rs.
use std::{fs, path::Path};

#[path = "../pinned.rs"]
mod pinned;

const TREE: &str = "36588c22713625dde71b46e34aa9922e9fbf3a0a";

fn patch(dir: &Path, file: &str, replacements: &[(&str, &str)]) {
    let path = dir.join(file);
    let mut text = fs::read_to_string(&path).unwrap().replace("\r\n", "\n");
    for (from, to) in replacements {
        assert_eq!(text.matches(*from).count(), 1, "{file} anchor {from}");
        text = text.replace(*from, to);
    }
    fs::write(path, text).unwrap();
}

fn main() {
    println!("cargo:rerun-if-changed=build.rs");
    let src = pinned::extract("metal2vulkan", TREE);
    // The atomic storage word is integer typed, but AIR's expected
    // pointer contains the original scalar. Preserve its bits in both
    // directions, including signed zero and NaN payloads.
    patch(
        &src,
        "lower/access/atomic.rs",
        &[
            ("Some(x) => Some(x),", "Some(x) => Some(bits(fb, x)?),"),
            (
                "local::emit_access(cx, fb, e, Some(old))?;",
                r#"let observed = if a.float {
                let ty = f32_ty(fb)?;
                fb.convert(ConvOp::Bitcast, old, ty)?
            } else {
                old
            };
            local::emit_access(cx, fb, e, Some(observed))?;"#,
            ),
        ],
    );
    let lib = src.join("lib.rs");
    let raw = fs::read_to_string(&lib).unwrap();
    let start = raw
        .find("pub(crate) use metal2vulkan_air as air;")
        .expect("crate header");
    fs::write(lib, &raw[start..]).unwrap();
    patch(
        &src,
        "lower/select.rs",
        &[(
            "!(sampled.combined.iter()).all(|k| sampled.identity.contains_key(k)),",
            r#"!sampled.combined.iter().all(|k| sampled.identity.contains_key(&(*k).into()))
                || !sampled.slot_heap.iter().all(|k| sampled.identity.contains_key(k)),"#,
        )],
    );
    let dir = src.join("lower/sampler");
    patch(
        &dir,
        "select.rs",
        &[
            (
                r#"    // A static texture sampled through an argument buffer's sampler would pair the slot's own
    // image with the heap sampler; it is not implemented.
    if crate::lower::access::handle::heap_sampler_target(cx, smp)?.is_some() {"#,
                r#"    if let Some(h) = crate::lower::access::handle::heap_sampler_target(cx, smp)? {
        if let HandleTarget::One(Candidate::Texture(index)) = texture {
            return select_slot(cx, call, index, SamplerArg::Heap(h), None);
        }
        // A simultaneous switch over multiple texture slots remains unsupported."#,
            ),
            (
                r#"        (ImageRef::Slot(_), SamplerArg::Heap(_)) => {
            return Err(
                Unsupported::argument_buffer(ArgumentBufferCause::HeapSamplerOnSlotTexture).into(),
            )
        }"#,
                r#"        (ImageRef::Slot(texture), SamplerArg::Heap(sampler)) => {
            let key = super::ImageKey { texture, compare };
            cx.families.sampler.slot_heap.insert(key);
            Source::SlotHeap { key, sampler }
        }"#,
            ),
        ],
    );
    // The image and sampler array class depend only on the texture and the
    // comparison mode. Keep static sampler checks and push fields per binding.
    patch(&dir, "mod.rs", &[
        (r#"A static
//! texture sampled through a heap sampler is not implemented (`ArgumentBufferTextures`, its cause
//! `HeapSamplerOnSlotTexture`)."#, "A single static\n//! texture slot can also use a sampler loaded from an argument buffer."),
        ("/// One combined image-sampler binding of the function,", r#"/// A sampled image and sampler array class, independent of sampler identity.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct ImageKey {
    pub texture: u32,
    pub compare: bool,
}

impl From<BindingKey> for ImageKey {
    fn from(key: BindingKey) -> Self {
        Self { texture: key.texture, compare: key.compare }
    }
}

/// One combined image-sampler binding of the function,"#),
        ("    Combined(BindingKey),", "    Combined(BindingKey),\n    /// A texture slot and a sampler ID from an argument buffer.\n    SlotHeap { key: ImageKey, sampler: ValueId },"),
        ("if let Source::HeapSampler { .. } = self.source {", "if let Source::HeapSampler { .. } | Source::SlotHeap { .. } = self.source {"),
        ("Source::HeapSampler { .. } => 56", "Source::HeapSampler { .. } | Source::SlotHeap { .. } => 56"),
        ("pub combined: BTreeSet<BindingKey>,", "pub combined: BTreeSet<BindingKey>,\n    pub slot_heap: BTreeSet<ImageKey>,"),
        ("pub identity: BTreeMap<BindingKey, IdentitySampling>", "pub identity: BTreeMap<ImageKey, IdentitySampling>"),
        ("for key in &cx.families.sampler.combined {", r#"let slots = &cx.families.sampler;
    let bindings = slots.combined.iter().map(|k| (ImageKey::from(*k), Some(k.sampler)));
    let dynamic = slots.slot_heap.iter().map(|k| (*k, None));
    for (key, static_sampler) in bindings.chain(dynamic) {"#),
        (r#"let sampler = CombinedSampler::new(key.sampler, key.compare, texel != TexelClass::Float);
        if let SamplerRef::Constexpr(words) = key.sampler {
            constexpr_desc(words, sampler.sampler_use(), cx.profile)?;
        }
        use crate::air::intrinsics::ImageDim as D;"#, "use crate::air::intrinsics::ImageDim as D;"),
        (r#"if let SamplerRef::Constexpr(_) = key.sampler {
            cx.push
                .insert(crate::pipeline::sym::PushField::ConstexprSampler(sampler));
        }
        let class"#,
         r#"if let Some(s @ SamplerRef::Constexpr(words)) = static_sampler {
            let sampler = CombinedSampler::new(s, key.compare, texel != TexelClass::Float);
            constexpr_desc(words, sampler.sampler_use(), cx.profile)?;
            cx.push.insert(crate::pipeline::sym::PushField::ConstexprSampler(sampler));
        }
        let class"#),
        ("*key,\n            IdentitySampling {", "key,\n            IdentitySampling {"),
        ("if plan.families.sampler.heap_sampler_decls.is_empty() {", "if plan.families.sampler.heap_sampler_decls.is_empty() && plan.families.sampler.slot_heap.is_empty() {"),
    ]);
    patch(
        &dir,
        "shared.rs",
        &[(
            "sampler.identity.get(&key)",
            "sampler.identity.get(&key.into())",
        )],
    );
    patch(&dir, "emit.rs", &[
        ("    key: super::BindingKey,\n) -> BResult<(SValue, super::IdentitySampling)> {",
         "    key: impl Into<super::ImageKey>,\n) -> BResult<(SValue, super::IdentitySampling)> {\n    let key = key.into();"),
        ("        Source::Combined(key) => {", r#"        Source::SlotHeap { key, sampler } => {
            let (img, i) = identity_image(cx, fb, key)?;
            let Some(g) = cx.decl.families.sampler.identity.get(&i.use_).copied() else {
                return Err(cx.fail(format!("missing sampler array for {key:?}")));
            };
            let index = heap_sampler_field(cx, fb, sampler, EntryField::Element)?;
            let base = fb.module().global_value(g)?;
            let p = fb.access_chain_non_uniform(base, index)?;
            let sampler = fb.load(p, MemAccess::default())?;
            Ok((Parts { img, sampler }, i.combined(), None))
        }
        Source::Combined(key) => {"#),
        ("(_, Source::HeapSampler { sampler, .. }) =>", "(_, Source::HeapSampler { sampler, .. } | Source::SlotHeap { sampler, .. }) =>"),
        ("Source::Combined(key) => Word::Slot(key.texture),", "Source::SlotHeap { key, .. } => Word::Slot(key.texture),\n        Source::Combined(key) => Word::Slot(key.texture),"),
    ]);
    patch(&dir, "chroma.rs", &[
        ("Source::Combined(key) => Bound::Slot(key.texture),", "Source::SlotHeap { key, .. } => Bound::Slot(key.texture),\n        Source::Combined(key) => Bound::Slot(key.texture),"),
        ("Source::HeapSampler { sampler, .. } =>", "Source::HeapSampler { sampler, .. } | Source::SlotHeap { sampler, .. } =>"),
    ]);
}
