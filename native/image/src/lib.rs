//! `cubby-image`：Cubby 原生后端的图像能力库。
//!
//! 纯库形态，不依赖协议层，不直接读写用户缓存：文件头尺寸探测、按需解码为 RGB8/RGBA8、
//! 按源格式编码的缩略图、dHash、GIF/多帧图像到动画 WebP、漫画条带重排。由桌面 sidecar
//! 协议或 Android 进程内原生库（`native/image-ffi`）承载。
//!
//! 资源上限通过 [`ImageLimits`] 按调用传入，不使用全局可变状态；旧的无 limits 参数入口
//! 使用 [`ImageLimits::DESKTOP`] 保持桌面 sidecar 的既有行为。

pub mod animation;
pub mod decode;
pub mod error;
pub mod hash;
pub mod info;
pub mod limits;
mod png_thumb;
pub mod strips;
pub mod thumb;

pub use animation::{
    AnimationWebp, frames_to_webp_lossy, frames_to_webp_lossy_paths,
    frames_to_webp_lossy_paths_with_info, frames_to_webp_lossy_with_info,
    frames_to_webp_lossy_with_limits, gif_to_webp_lossless, gif_to_webp_lossless_with_info,
    gif_to_webp_lossless_with_limits,
};
pub use decode::{
    CancelCallback, RasterImage, RasterLayout, decode_from_memory, decode_from_memory_with_limits,
    decode_image, decode_image_with_detected_alpha, decode_image_with_layout,
    decode_image_with_limits,
};
pub use error::{ImageError, ImageResult};
pub use hash::{dhash, dhash_with_limits};
pub use info::{detect_supported_format, image_dimensions, image_dimensions_with_limits};
pub use limits::{
    ImageLimits, MAX_ANIMATION_FRAME_BYTES, MAX_ANIMATION_FRAMES, MAX_ANIMATION_OUTPUT_BYTES,
    MAX_ANIMATION_TOTAL_PIXELS, MAX_DECODE_PIXELS, MAX_IMAGE_SIDE, MAX_REORDER_SEGMENTS,
    MAX_SOURCE_FILE_BYTES, MAX_STRIP_OUTPUT_BYTES, MAX_THUMBNAIL_BYTES, MAX_THUMBNAIL_DIMENSION,
};
pub use strips::{
    reorder_rgb_rows, reorder_strips_jpeg, reorder_strips_jpeg_with_info_with_limits,
    reorder_strips_jpeg_with_limits,
};
pub use thumb::{
    resize_rgb, resize_rgba, thumbnail, thumbnail_dimensions, thumbnail_dimensions_in_box,
    thumbnail_jpeg, thumbnail_jpeg_with_dimensions, thumbnail_with_dimensions,
    thumbnail_with_dimensions_cancellable, thumbnail_with_dimensions_in_box,
    thumbnail_with_dimensions_in_box_cancellable,
    thumbnail_with_dimensions_in_box_cancellable_with_limits,
};
