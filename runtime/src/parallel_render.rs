// SPDX-License-Identifier: LGPL-3.0-or-later
impl RenderCommandEncoder {
    /// Start another Metal child encoder inside the same render pass.
    ///
    /// A child has no bindings or inherited raster state. The pass, attachment
    /// copies, resource hazards and command buffer ownership remain shared.
    /// Never close the Vulkan rendering here or replay its clear/resolve actions.
    pub fn next_parallel_child(&mut self) -> Result<(), Error> {
        self.set_visibility_result_mode(VisibilityResultMode::Disabled, 0)?;
        self.tables = std::array::from_fn(|_| Tables::new());
        self.memoryless = false;
        self.pipeline = None;
        self.base = None;
        self.words = 0;
        self.srgb = [0; 2];
        self.chroma = Chroma::default();
        self.folded = false;
        self.factors = None;
        self.patch_indices = [0; 2];
        self.renders_into = false;
        self.depths = Depths::default();
        self.refused = Some(DrawKind::AttachmentFormats);
        self.fold = false;
        self.tests = Tests::of(&DepthStencilDescriptor::default());
        self.recorded = None;
        let [width, height] = self.pass.area;
        self.viewports = [Viewport {
            origin_x: 0.0,
            origin_y: 0.0,
            width: f64::from(width),
            height: f64::from(height),
            znear: 0.0,
            zfar: 1.0,
        }; MAX_VIEWPORTS];
        self.viewport_count = 1;
        self.scissors = [[[0, width], [0, height]]; MAX_VIEWPORTS];
        self.scissor_count = 1;
        self.cull_mode = CullMode::None;
        self.winding = Winding::Clockwise;
        self.stencil_reference = [0; 2];
        self.blend_color = [0.0; 4];
        self.alpha_test = alpha_test_code(1.0);
        self.line_width = 1.0;
        self.raster = Raster {
            positions: self.pass.positions.is_some(),
            ..Raster::default()
        };
        self.depth_bias = [0.0; 3];
        self.biased = false;
        self.hidden = false;
        self.dirty = ALL;
        self.topology = None;
        self.clear_attachment_reads();
        self.facts = Facts::default();
        self.declared = Declarations::default();
        self.push.clear();
        for block in &mut self.blocks {
            block.clear();
        }
        self.changed();
        Ok(())
    }
}
