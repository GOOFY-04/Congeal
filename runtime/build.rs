// SPDX-License-Identifier: LGPL-3.0-or-later
// Changes to metal2vulkan-runtime at the revision in ../pinned.rs.
use std::fs;

#[path = "../pinned.rs"]
mod pinned;

const TREE: &str = "a60b16bed5eb87ded9752a2851508cce4faedf70";

fn replace(source: &mut String, from: &str, to: &str) {
    assert_eq!(source.matches(from).count(), 1, "runtime anchor {from}");
    *source = source.replace(from, to);
}

fn main() {
    println!("cargo:rerun-if-changed=build.rs");
    println!("cargo:rerun-if-changed=src/range.rs");
    println!("cargo:rerun-if-changed=src/parallel_render.rs");
    let src = pinned::extract("metal2vulkan-runtime", TREE);
    let lib = src.join("lib.rs");
    let raw = fs::read_to_string(&lib).unwrap();
    fs::write(lib, &raw[raw.find("mod alias;").expect("crate header")..]).unwrap();

    let floor = src.join("floor.rs");
    let mut raw = fs::read_to_string(&floor).unwrap().replace("\r\n", "\n");
    let anchor = "    let indirect_commands = indirect_commands(device, &mut features);";
    // The device query is true only if this adapter supports the entire BC family.
    // Enable the matching core feature at device creation, even without multi-draw.
    let mut extra = String::from(
        "\n    features.core.texture_compression_bc = reported.core.texture_compression_bc;",
    );
    if std::env::var_os("CARGO_FEATURE_MULTI_DRAW").is_some() {
        // Ordinary indirect ranges need this feature even without mesh stages.
        extra.push_str("\n    features.core.multi_draw_indirect = reported.core.multi_draw_indirect;");
    }
    replace(&mut raw, anchor, &format!("{anchor}{extra}"));
    fs::write(floor, raw).unwrap();
    local_shared(&src);
    println!("cargo:rerun-if-changed=src/present.rs");
    let texture = src.join("texture.rs");
    let mut raw = fs::read_to_string(&texture).unwrap().replace("\r\n", "\n");
    // The pinned runtime creates renderable 3D images with
    // TYPE_2D_ARRAY_COMPATIBLE, and already uses barrier_layers for the
    // whole mip. Only the attachment view names individual depth planes.
    // Vulkan VUIDs 02724 and 02725 bound the view by this mip's depth.
    replace(
        &mut raw,
        "(TextureType::Type3D, Some(plane)) if layers == 1 => Some(plane),",
        "(TextureType::Type3D, Some(plane)) => Some(plane),",
    );
    replace(
        &mut raw,
        "if slices(d) - slice < layers {",
        "if plane.is_none() && slices(d) - slice < layers {",
    );
    replace(
        &mut raw,
        "plane.filter(|&plane| plane >= (d.depth >> level).max(1))",
        "plane.filter(|&plane| layers == 0 || plane.saturating_add(layers) > (d.depth >> level).max(1))",
    );
    raw.push('\n');
    raw.push_str(&fs::read_to_string("src/present.rs").unwrap());
    fs::write(texture, raw).unwrap();

    let device = src.join("device.rs");
    let mut raw = fs::read_to_string(&device).unwrap().replace("\r\n", "\n");
    replace(
        &mut raw,
        "    pub(crate) max_allocations: u32,",
        "    pub(crate) max_allocations: u32,\n    pub(crate) indirect_limit: u32,",
    );
    let prop =
        "        let max_allocations = properties.properties.limits.max_memory_allocation_count;";
    replace(&mut raw, prop, &format!("{prop}\n        let indirect_limit = if capabilities.features.core.multi_draw_indirect == vk::TRUE {{
            properties.properties.limits.max_draw_indirect_count
        }} else {{
            1
        }};"));
    replace(
        &mut raw,
        "\n            max_allocations,\n",
        "\n            max_allocations,\n            indirect_limit,\n",
    );
    fs::write(device, raw).unwrap();

    let encoder = src.join("render_encoder.rs");
    let mut raw = fs::read_to_string(&encoder).unwrap().replace("\r\n", "\n");
    // The experimental graphics profile permits sparse render sampler slots.
    // Keep the actual format, argument table indices and compute limit unchanged.
    replace(&mut raw, "samplers: vec![None; SAMPLER_SLOTS as usize]",
        "samplers: vec![None; 2 * SAMPLER_SLOTS as usize]");
    replace(&mut raw, "if index >= SAMPLER_SLOTS {", "if index >= 2 * SAMPLER_SLOTS {");
    replace(
        &mut raw,
        "    Indirect {\n        arguments: &'a Buffer,",
        "    Indirect {\n        count: u32,\n        arguments: &'a Buffer,",
    );
    replace(
        &mut raw,
        "        Ok(Call::Indirect {\n            arguments,",
        "        Ok(Call::Indirect {\n            count: 1,\n            arguments,",
    );
    replace(
        &mut raw,
        "Call::Indirect {\n                            arguments, offset, ..",
        "Call::Indirect {\n                            count, arguments, offset, ..",
    );
    replace(&mut raw, "at + offset,\n                                    1,\n                                    stride,",
        "at + offset,\n                                    count,\n                                    stride,");
    replace(
        &mut raw,
        "device.cmd_draw_indirect(command, reached, at + offset, 1, stride)",
        "device.cmd_draw_indirect(command, reached, at + offset, count, stride)",
    );
    raw.push('\n');
    raw.push_str(&fs::read_to_string("src/range.rs").unwrap());
    raw.push('\n');
    raw.push_str(&fs::read_to_string("src/parallel_render.rs").unwrap());
    fs::write(encoder, raw).unwrap();
    if std::env::var_os("CARGO_FEATURE_GRID_2D").is_some() {
        fixed_grid(&src);
    }
    if std::env::var_os("CARGO_FEATURE_GPU_PROFILE").is_some() {
        profile(&src);
    }
}

// Retain the pinned allocator's block accounting, mapping and cleanup on
// both attempts. Only the preferred Vulkan memory type can differ.
fn local_shared(src: &std::path::Path) {
    println!("cargo:rerun-if-changed=src/local_shared.rs");
    let file = src.join("memory.rs");
    let mut code = fs::read_to_string(&file).unwrap().replace("\r\n", "\n");
    replace(
        &mut code,
        "fn make_allocation(\n",
        "fn make_typed_allocation(\n",
    );
    let init = "    site: Option<Site>,\n) -> Result<Allocation, Error> {\n    let device = &core.device;";
    let with_type = init.replace(") ->", "    preferred: Option<u32>,\n) ->");
    replace(&mut code, init, &with_type);
    code.push('\n');
    code.push_str(include_str!("src/local_shared.rs"));
    let anchor = "    let requirements = unsafe { device.get_buffer_memory_requirements(buffer) };";
    replace(
        &mut code,
        anchor,
        &format!("{anchor}\n    let index = preferred.filter(|i| requirements.memory_type_bits & (1 << i) != 0)\n        .unwrap_or_else(|| core.memory_type(class));"),
    );
    replace(
        &mut code,
        ".memory_type_index(core.memory_type(class))",
        ".memory_type_index(index)",
    );
    replace(
        &mut code,
        "device_local: !spilled && core.device_local & (1 << core.memory_type(class)) != 0,",
        "device_local: !spilled && core.device_local & (1 << index) != 0,",
    );
    fs::write(file, code).unwrap();
}

// MultiRegion 0 computes positions from the specialized local size. The
// translator only assigns Form::Tiled when the partition is unobservable.
// Reuse the existing direct/whole path, including its nonuniform edge guard.
// Heights divisible by eight leave at most 24 inactive rows. Allow that
// padding on tall grids only, bounding the extra invocations to 1/16.
fn fixed_grid(src: &std::path::Path) {
    let file = src.join("encoder.rs");
    let mut code = fs::read_to_string(&file).unwrap().replace("\r\n", "\n");
    let anchor = "        Form::Tiled => {\n            let tile = grid_tile(threads);";
    let arm = r#"        Form::Tiled if threads[2] == 1
            && threads[0] >= 32 && threads[0].is_multiple_of(8)
            && threads[1] >= 64 && threads[1].is_multiple_of(8)
            && (threads[1].is_multiple_of(32) || threads[1] >= 384) => whole([8, 32, 1]),"#;
    replace(&mut code, anchor, &format!("{arm}\n{anchor}"));
    fs::write(file, code).unwrap();
}

// Only diagnostic builds carry extra Vulkan timestamp queries. Keep the
// normal recorder, synchronization and command ownership unchanged.
fn profile(src: &std::path::Path) {
    println!("cargo:rerun-if-changed=src/profile.rs");
    let file = src.join("command.rs");
    let mut code = fs::read_to_string(&file).unwrap().replace("\r\n", "\n");
    for (anchor, insertion) in [
        ("pub(crate) struct CbState {", "    trace: Option<GpuTrace>,"),
        ("pub(crate) struct Building {", "    trace: Option<GpuTrace>,"),
        ("state: Mutex::new(CbState {", "                    trace: None,"),
        ("building: Some(Box::new(Building {", "                        trace: None,"),
        ("        self.last().command = Some(command);", "        self.gpu_begin();"),
        ("    pub(crate) fn close_encoder(&self, mut building: Box<Building>) {",
         "        building.gpu_mark(1, 0);"),
        ("        (building.device.core().counters).add(&mut building.tally);\n        let Building {",
         "            trace,"),
        ("        state.stamps = stamps;", "        state.trace = trace;"),
    ] {
        replace(&mut code, anchor, &format!("{anchor}\n{insertion}"));
    }
    code.push('\n');
    code.push_str(&fs::read_to_string("src/profile.rs").unwrap());
    fs::write(file, code).unwrap();

    let file = src.join("encoder.rs");
    let mut code = fs::read_to_string(&file).unwrap().replace("\r\n", "\n");
    replace(
        &mut code,
        "        recorded\n    }",
        r#"        if recorded.is_ok() {
            let kind = match module {
                Module::Whole => 2,
                Module::Tiles => 3,
                Module::Partial => 4,
                Module::Emulated => 5,
                Module::EmulatedPartial => 6,
            };
            recording(&mut self.building).gpu_mark(kind, inner.id);
        }
        recorded
    }"#,
    );
    fs::write(file, code).unwrap();
}
