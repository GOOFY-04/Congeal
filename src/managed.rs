//! Named CPU backing for standalone managed textures. The runtime implements
//! replace/get and full-resource synchronization. Keep the layout as well so
//! a single-slice sync can use a regular image-to-buffer blit in stream order.
use crate::{describe, Result};
use rt::{BytesPlace, TextureDescriptor, TextureType};
use std::sync::Arc;

struct Backing {
    buffer: rt::Buffer,
    _block: rt::Block,
}

pub(crate) struct Managed {
    backing: Arc<Backing>,
    slices: u32,
    places: Vec<BytesPlace>,
}

fn layout(d: &TextureDescriptor, bytes: u64) -> Result<(u32, Vec<BytesPlace>, u64)> {
    let slices = match d.texture_type {
        TextureType::Type3D if d.array_length == 1 && (1..=2048).contains(&d.depth)
            && d.width.max(d.height) <= 2048 => 1,
        TextureType::Type2D if d.array_length == 1 => 1,
        TextureType::Type2DArray => d.array_length,
        TextureType::Cube if d.array_length == 1 => 6,
        TextureType::CubeArray => d.array_length.checked_mul(6).ok_or("too many cube faces")?,
        _ => return Err("unsupported managed texture type".into()),
    };
    let levels = d.mipmap_level_count;
    if d.width == 0
        || d.height == 0
        || d.width.max(d.height) > 16384
        || levels == 0
        || (d.texture_type != TextureType::Type3D && d.depth != 1)
        || levels > 32 - d.width.max(d.height).max(d.depth).leading_zeros()
        || !(1..=2048).contains(&slices)
        || !matches!(bytes, 1 | 2 | 4 | 8 | 16)
        || translator::metal::format::is_depth_stencil(d.pixel_format)
    {
        return Err("unsupported managed texture layout".into());
    }
    let [bw, bh] = translator::metal::format::block_extent(d.pixel_format).unwrap_or([1, 1]);
    let mut places = Vec::with_capacity((levels * slices) as usize);
    let mut offset = 0u64;
    for level in 0..levels {
        let w = (d.width >> level).max(1);
        let h = (d.height >> level).max(1);
        let row = u64::from(w.div_ceil(bw)) * bytes;
        let image = row * u64::from(h.div_ceil(bh));
        let volume = image * u64::from((d.depth >> level).max(1));
        for _ in 0..slices {
            places.push(BytesPlace {
                offset,
                bytes_per_row: row,
                bytes_per_image: image,
            });
            offset = offset
                .checked_add(volume)
                .filter(|&n| n <= rt::MAX_BUFFER_LENGTH)
                .ok_or("managed texture backing exceeds the maximum buffer length")?;
        }
    }
    Ok((slices, places, offset))
}

impl Managed {
    pub(crate) fn create(
        dev: &rt::Device,
        d: &TextureDescriptor,
        index: Option<u32>,
    ) -> Result<(rt::Texture, Box<Self>)> {
        let bytes = dev
            .pixel_format_info(u64::from(d.pixel_format.as_raw()))
            .words[0];
        let (slices, places, len) = layout(d, bytes)?;
        let block = dev
            .take_block(rt::MemoryClass::Shared, len)
            .map_err(describe)?;
        let buffer = dev
            .new_buffer(block.id, 0, len, Some(0))
            .map_err(describe)?;
        let texture = dev
            .new_managed_texture(d, index, &buffer, &places)
            .map_err(describe)?;
        let backing = Arc::new(Backing {
            buffer,
            _block: block,
        });
        Ok((
            texture,
            Box::new(Self {
                backing,
                slices,
                places,
            }),
        ))
    }

    pub(crate) fn view(
        &self,
        base_level: u32,
        levels: u32,
        base_slice: u32,
        slices: u32,
    ) -> Result<Box<Self>> {
        let mut places = Vec::new();
        let end = base_slice
            .checked_add(slices)
            .filter(|&v| v <= self.slices && slices != 0)
            .ok_or("invalid managed slice range")?;
        let stop = base_level
            .checked_add(levels)
            .filter(|&v| v <= self.places.len() as u32 / self.slices && levels != 0)
            .ok_or("invalid managed level range")?;
        for level in base_level..stop {
            let start = level * self.slices;
            places.extend_from_slice(
                &self.places[(start + base_slice) as usize..(start + end) as usize],
            );
        }
        Ok(Box::new(Self {
            backing: self.backing.clone(),
            slices,
            places,
        }))
    }

    pub(crate) fn synchronize(
        &self,
        blit: &mut rt::BlitCommandEncoder,
        texture: &rt::Texture,
        slice: u32,
        level: u32,
    ) -> Result<()> {
        let d = texture.descriptor();
        if slice >= self.slices || level >= d.mipmap_level_count {
            return Err("invalid managed texture slice or level".into());
        }
        let place = self.places[(level * self.slices + slice) as usize];
        let size = [d.width, d.height, d.depth].map(|n| (n >> level).max(1));
        blit.copy_from_texture_to_buffer(
            texture,
            rt::TexturePlace {
                origin: [0; 3],
                level,
                slice,
            },
            size,
            &self.backing.buffer,
            rt::BufferLayout {
                offset: place.offset,
                bytes_per_row: place.bytes_per_row,
                bytes_per_image: place.bytes_per_image,
            },
        )
        .map_err(describe)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn volume_uses_one_place_per_level_with_a_shrinking_depth() {
        let mut d = TextureDescriptor::new(TextureType::Type3D, rt::PixelFormat::R8Unorm, 3, 2);
        d.depth = 5;
        d.mipmap_level_count = 3;
        let (slices, places, len) = layout(&d, 1).unwrap();
        assert_eq!((slices, places.len(), len), (1, 3, 33));
        assert_eq!(places[0].bytes_per_image, 6);
        assert_eq!((places[1].offset, places[2].offset), (30, 32));
        d.array_length = 2;
        assert!(layout(&d, 1).is_err());
        d.array_length = 1;
        d.depth = 0;
        assert!(layout(&d, 1).is_err());
    }

    #[test]
    fn named_places_are_level_major_and_block_rounded() {
        let mut d =
            TextureDescriptor::new(TextureType::Type2DArray, rt::PixelFormat::R8Unorm, 13, 9);
        d.array_length = 2;
        d.mipmap_level_count = 4;
        let (slices, places, len) = layout(&d, 1).unwrap();
        assert_eq!((slices, len), (2, (117 + 24 + 6 + 1) * 2));
        assert_eq!(places[3].offset, 117 * 2 + 24);
        assert_eq!(places[7].offset, len - 1);
        d.texture_type = TextureType::CubeArray;
        d.height = d.width;
        d.pixel_format = rt::PixelFormat::BC1RGBA;
        let (slices, places, len) = layout(&d, 8).unwrap();
        assert_eq!((slices, len), (12, (16 + 4 + 1 + 1) * 8 * 12));
        assert_eq!(places[12].bytes_per_row, 16);
        d.array_length = u32::MAX;
        assert!(layout(&d, 8).is_err());
        d.array_length = 1;
        d.mipmap_level_count = 5;
        assert!(layout(&d, 8).is_err());
    }
}
