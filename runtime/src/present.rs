// SPDX-License-Identifier: LGPL-3.0-or-later
#[cfg(windows)]
impl Texture {
    /// Return a borrowed drawable source after the producer has been scheduled.
    /// Only ordinary, single-image, single-level BGRA render targets can escape.
    /// The consumer keeps the texture alive through the copy, uses the runtime's
    /// own queue and restores the returned home layout before releasing its lock.
    pub fn presentation_source(&self) -> Option<(vk::Image, vk::ImageLayout, vk::Format)> {
        let image = self.inner.image_of()?;
        let d = self.descriptor();
        if self.inner.view.is_some()
            || !matches!(image.backing, Backing::Own(..) | Backing::Placed(_))
            || image.drawable.is_some()
            || d.sample_count != 1
            || d.mipmap_level_count != 1
            || d.depth != 1
            || d.array_length != 1
            || !image
                .made_usage
                .contains(vk::ImageUsageFlags::TRANSFER_SRC | vk::ImageUsageFlags::COLOR_ATTACHMENT)
            || !matches!(
                image.format,
                vk::Format::B8G8R8A8_UNORM | vk::Format::B8G8R8A8_SRGB
            )
        {
            return None;
        }
        Some((image.image, image.home, image.format))
    }
}
