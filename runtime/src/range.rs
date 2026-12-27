// SPDX-License-Identifier: LGPL-3.0-or-later
impl RenderCommandEncoder {
    /// Record a dense range following a successful scalar draw in the same state.
    /// A zero result asks the caller to replay scalars, including their individual
    /// errors. Never map or inspect the GPU-generated argument contents here.
    pub fn try_indirect_range(
        &mut self,
        primitive: PrimitiveType,
        indices: Option<IndexBuffer<'_>>,
        arguments: &Buffer,
        offset: u64,
        requested: u32,
    ) -> Result<u32, Error> {
        let count = requested.min(self.core.indirect_limit);
        if count < 2
            || !self.drew
            || !self.facts.held
            || self.dirty != 0
            || self.dirty_offsets != [0; TABLES]
            || self.facts.attachments
            || self.facts.managed
            || self.facts.host
            || !self.shadowed.is_empty()
            || self.visibility.is_some()
            || self.memoryless
            || self.core.heap_ids.any_linked()
            || self.building.as_ref().is_none_or(|b| b.copies_over())
            || arguments.managed_overs().is_some()
            || indices.is_some_and(|i| i.buffer.managed_overs().is_some())
        {
            return Ok(0);
        }
        let Some(state) = &self.pipeline else {
            return Ok(0);
        };
        let compiled = &state.inner.compiled;
        let draws = &compiled.draws;
        // The pinned translator only emits DrawIndex for mesh launches and
        // region viewport variants. No writes or attachment feedback may
        // require a per-draw barrier or a replay between two Vulkan calls.
        if compiled.mesh.is_some()
            || draws.patches
            || draws.selects_viewport
            || self.viewport_count != 1
            || draws.stencil_bit.is_some()
            || draws.writes_memory
            || draws.writes_unbound
            || draws.reads_unbound
            || !draws.fetched.is_empty()
            || draws.inputs
        {
            return Ok(0);
        }
        let bytes = u64::from(count) * indirect_bytes(indices.is_some());
        if self.arguments_checked(arguments, offset, bytes).is_err() {
            return Ok(0);
        }
        let call = Call::Indirect {
            arguments,
            offset,
            count,
            indices,
            patches: None,
        };
        self.draw(primitives(primitive), call, None)?;
        Ok(count)
    }
}
