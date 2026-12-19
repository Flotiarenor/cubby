//! `cubby-image`：Cubby 原生后端的图像能力库。
//!
//! 纯库形态，不依赖协议层，不直接读写用户缓存：文件头尺寸探测、按需解码为 RGB8/RGBA8、
//! 按源格式编码的缩略图、dHash、GIF/多帧图像到动画 WebP、漫画条带重排。后续由 sidecar 协议或
//! Android 进程内原生库承载。

pub mod animation;
pub mod decode;
pub mod error;
pub mod hash;
pub mod info;
pub mod limits;
mod png_thumb;
pub mod strips;
pub mod thumb;

pub use animation::{frames_to_webp_lossy, gif_to_webp_lossless};
pub use decode::{
    CancelCallback, RasterImage, RasterLayout, decode_from_memory, decode_image,
    decode_image_with_detected_alpha, decode_image_with_layout,
};
pub use error::{ImageError, ImageResult};
pub use hash::dhash;
pub use info::image_dimensions;
pub use limits::{
    MAX_ANIMATION_FRAMES, MAX_ANIMATION_TOTAL_PIXELS, MAX_DECODE_PIXELS, MAX_IMAGE_SIDE,
    MAX_THUMBNAIL_BYTES,
};
pub use strips::{reorder_rgb_rows, reorder_strips_jpeg};
pub use thumb::{
    resize_rgb, resize_rgba, thumbnail, thumbnail_dimensions, thumbnail_dimensions_in_box,
    thumbnail_jpeg, thumbnail_jpeg_with_dimensions, thumbnail_with_dimensions,
    thumbnail_with_dimensions_cancellable, thumbnail_with_dimensions_in_box,
    thumbnail_with_dimensions_in_box_cancellable,
};
