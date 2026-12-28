// SPDX-License-Identifier: LGPL-3.0-or-later
// Included in the pinned command module only for gpu-profile builds.
// A trace owns its pool for the lifetime of a single command buffer. The
// queue retains CbInner while submitted, including on abandonment or loss.
const TRACE_LIMIT: usize = 1024;

struct GpuTrace {
    core: Arc<Core>,
    pool: vk::QueryPool,
    labels: Vec<(u32, u64)>,
    overflow: bool,
}

impl Drop for GpuTrace {
    fn drop(&mut self) {
        // SAFETY: an uncommitted recorder can no longer be submitted, or
        // retirement has finished executing all commands referencing the pool.
        unsafe { self.core.device.destroy_query_pool(self.pool, None) };
    }
}

impl Building {
    fn gpu_begin(&mut self) {
        if self.trace.as_ref().is_some_and(|t| t.labels.is_empty()) {
            self.gpu_mark(0, 0);
        }
    }

    pub(crate) fn gpu_mark(&mut self, kind: u32, content: u64) {
        let Some(trace) = &mut self.trace else {
            return;
        };
        let Some(cmd) = self.gpu.segments.last().and_then(|s| s.command) else {
            return;
        };
        if trace.labels.len() == TRACE_LIMIT {
            trace.overflow = true;
            return;
        }
        let slot = trace.labels.len() as u32;
        let stage = if slot == 0 {
            vk::PipelineStageFlags2::TOP_OF_PIPE
        } else {
            vk::PipelineStageFlags2::BOTTOM_OF_PIPE
        };
        // SAFETY: a fresh host-reset query from this recording's own device.
        // All marks are outside rendering and the pool outlives execution.
        unsafe {
            trace
                .core
                .device
                .cmd_write_timestamp2(cmd, stage, trace.pool, slot);
        }
        trace.labels.push((kind, content));
    }
}

impl CommandBuffer {
    /// Enable timestamps after each compute dispatch and closed encoder.
    /// Call before starting any encoders. These queries affect GPU scheduling.
    pub fn enable_gpu_trace(&self) -> Result<bool, Error> {
        self.building(|b| {
            if b.started || b.trace.is_some() {
                return Ok(false);
            }
            let core = Arc::clone(b.device.core());
            let info = vk::QueryPoolCreateInfo::default()
                .query_type(vk::QueryType::TIMESTAMP)
                .query_count(TRACE_LIMIT as u32);
            // SAFETY: no command references this fresh pool.
            let pool = unsafe { core.device.create_query_pool(&info, None) }
                .map_err(Error::vulkan("vkCreateQueryPool"))?;
            times::reset(&core.device, pool, 0, TRACE_LIMIT as u32);
            b.trace = Some(GpuTrace {
                core,
                pool,
                labels: Vec::new(),
                overflow: false,
            });
            Ok(true)
        })
    }

    /// Return kind, pipeline content ID and elapsed nanoseconds since the
    /// previous mark. Incomplete or truncated results are never returned.
    pub fn gpu_trace(&self) -> Option<Vec<[u64; 3]>> {
        let state = self.state();
        if state.status != CommandBufferStatus::Completed || !state.finished {
            return None;
        }
        let trace = state.trace.as_ref()?;
        if trace.overflow || trace.labels.is_empty() {
            return None;
        }
        let mut ticks = vec![0u64; trace.labels.len()];
        // SAFETY: no writer still uses this query range. Never wait for a
        // query that did not become available before the completion signal.
        unsafe {
            trace.core.device.get_query_pool_results(
                trace.pool,
                0,
                &mut ticks,
                vk::QueryResultFlags::TYPE_64,
            )
        }
        .ok()?;
        Some(
            trace.labels[1..]
                .iter()
                .zip(ticks.windows(2))
                .map(|(&(kind, id), pair)| {
                    [u64::from(kind), id, trace.core.ticks.span(pair[0], pair[1])]
                })
                .collect(),
        )
    }
}
