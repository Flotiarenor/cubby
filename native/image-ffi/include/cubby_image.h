/*
 * cubby_image.h — Cubby 图像能力稳定 C ABI（ABI v1）
 *
 * 目标：Android 进程内 cdylib（libcubby_image.so，Python ctypes / JNI 加载）与桌面
 * cubby_image_ffi.dll / libcubby_image_ffi.so（可复制为 cubby_image.dll / libcubby_image.so）。
 * 不启动 sidecar，不依赖 cubby-kernel-core，
 * 不链接 GStreamer 或 Windows 媒体解码器。
 *
 * 错误码（int32_t 返回值）：
 *   0 CUBBY_IMAGE_OK                 成功
 *   1 CUBBY_IMAGE_ERR_UNSUPPORTED    路径扩展名不在白名单、或内存字节/无扩展名提示时无法识别格式
 *   2 CUBBY_IMAGE_ERR_INVALID_IMAGE  受支持扩展名/格式的图像内容损坏、截断或解码失败（含
 *                                     受支持扩展名但内容为垃圾字节的路径，如 fake.png 存文本）
 *   3 CUBBY_IMAGE_ERR_TOO_LARGE      尺寸/像素/帧数/源文件/输出超过限制
 *   4 CUBBY_IMAGE_ERR_IO             文件不存在、无权限、非普通文件等
 *   5 CUBBY_IMAGE_ERR_CANCELLED      调用方已触发取消
 *   6 CUBBY_IMAGE_ERR_INTERNAL       编码器失败、panic 等
 *   7 CUBBY_IMAGE_ERR_INVALID_ARGUMENT 调用参数非法或越界（空指针、非 UTF-8、相对路径、
 *                                      路径过长、包围盒/质量/段数越界、全零 limits 等）
 *
 * 内存所有权：
 *   - 带 CubbyImageBuffer 输出的函数成功时由 Rust 分配 data；调用方复制后必须调用
 *     cubby_image_buffer_free(&buf)。mime 指向静态字符串，不需要释放。失败时返回错误码
 *     且输出结构在入口与失败路径都被清零（data = NULL, len = 0）。
 *   - cubby_image_buffer_free 会释放 data 并把整个结构清零；对同一结构体重复调用安全。
 *     但把一个非空输出结构体重新用于下一次调用前，必须先对旧缓冲调用本函数释放，
 *     否则旧分配会被覆盖泄漏；不要把同一 data 复制给两个结构体分别释放，也不要用
 *     free()/delete 释放 data。传入本函数的必须是本库写入或全零清零过的结构体。
 *   - cubby_image_cancel_create 的句柄由 cubby_image_cancel_free 释放，且每个非空句柄
 *     只能释放一次（重复 free 是未定义行为，与对同一结构体幂等清零的 buffer_free 不同）。
 *     调用方必须保持句柄存活直到所有使用它的调用返回；cubby_image_cancel_free 不得与
 *     trigger 或任何仍在使用该句柄的调用入口/执行并发。各入口会在任何参数/路径/文件校验
 *     之前尽早复制取消标志的原子引用并持有到调用返回，但这只是内部生命周期加固，不改变
 *     调用方必须保持句柄存活到调用返回的义务；不得释放后继续使用旧指针。
 *
 * 线程与取消：
 *   - 库内无全局锁、无全局可变解码器；不同调用可并发执行。取消句柄基于原子标志，可从
 *     任意线程 trigger，多个调用可共享同一句柄。
 *   - 取消在阶段/逐帧检查点生效（解码前后、缩放/重排/编码前后、动画逐帧）；底层单次
 *     解码器/编码器调用内部不可抢占。
 *
 * 资源上限：
 *   - limits 传 NULL 使用编译目标默认值：Android 为移动端预算，其余平台为桌面预算
 *     （可用 cubby_image_default_limits 获取并修改后显式传入）。limits 必须所有字段非零。
 *   - 动画输出上限独立于缩略图/条带输出上限，不复用缩略图的 8 MiB。它是编码后检查
 *     （Encoder::finalize 之后先复制输出，再对 to_vec 结果复核一次），不是峰值内存上限：
 *     编码器内部会累计编码帧数据，输出接近上限时瞬时内存可高于上限本身。
 *   - max_file_bytes 约束路径型缩略图/dHash/dimensions/GIF 的源文件与条带字节输入；
 *     ugoira 帧路径是例外，逐帧只按 max_animation_frame_bytes 限制。
 *   - 扩展名白名单为 png/jpg/jpeg/gif/bmp/webp（gif_to_webp 仅 gif；ugoira 每帧同白名单）。
 *     路径入口先校验扩展名：不在白名单→unsupported；通过后由 ImageReader 以内容魔数优先、
 *     无法识别时沿用扩展名提示构造解码器，受支持扩展名但内容为垃圾/截断（如 fake.png 存
 *     文本）→invalid_image。内存字节输入（reorder_strips）没有路径提示，无法识别魔数→
 *     unsupported。内容魔数可识别时优先于扩展名提示。
 */
#ifndef CUBBY_IMAGE_H
#define CUBBY_IMAGE_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define CUBBY_IMAGE_ABI_VERSION 1u
/* 路径字符串最大字节数（UTF-8，不含结尾 NUL）。 */
#define CUBBY_IMAGE_MAX_PATH_BYTES 32768u

typedef enum CubbyImageStatus {
    CUBBY_IMAGE_OK = 0,
    CUBBY_IMAGE_ERR_UNSUPPORTED = 1,
    CUBBY_IMAGE_ERR_INVALID_IMAGE = 2,
    CUBBY_IMAGE_ERR_TOO_LARGE = 3,
    CUBBY_IMAGE_ERR_IO = 4,
    CUBBY_IMAGE_ERR_CANCELLED = 5,
    CUBBY_IMAGE_ERR_INTERNAL = 6,
    CUBBY_IMAGE_ERR_INVALID_ARGUMENT = 7
} CubbyImageStatus;

typedef enum CubbyImageFormat {
    CUBBY_IMAGE_FORMAT_UNKNOWN = 0,
    CUBBY_IMAGE_FORMAT_JPEG = 1,
    CUBBY_IMAGE_FORMAT_PNG = 2,
    CUBBY_IMAGE_FORMAT_GIF = 3,
    CUBBY_IMAGE_FORMAT_BMP = 4,
    CUBBY_IMAGE_FORMAT_WEBP = 5
} CubbyImageFormat;

/* 字段顺序与 Rust #[repr(C)] 的 CubbyImageLimits 完全一致。字段含义见 README.md。 */
typedef struct CubbyImageLimits {
    uint32_t max_side;
    uint32_t max_animation_frames;
    uint64_t max_decode_pixels;
    uint64_t max_file_bytes;
    uint64_t max_thumbnail_output_bytes;
    uint64_t max_strip_output_bytes;
    uint64_t max_animation_total_pixels;
    uint64_t max_animation_output_bytes;
    uint64_t max_animation_frame_bytes;
} CubbyImageLimits;

/* frames：静态图输出为 1，动画输出为实际帧数。mime 为静态字符串。 */
typedef struct CubbyImageBuffer {
    uint8_t *data;
    size_t len;
    uint32_t width;
    uint32_t height;
    uint32_t frames;
    uint32_t format; /* CubbyImageFormat */
    const char *mime;
} CubbyImageBuffer;

typedef struct CubbyImageCancel CubbyImageCancel; /* opaque */

/* 返回 ABI 版本（当前为 1）。 */
uint32_t cubby_image_abi_version(void);

/* 将当前平台默认资源上限写入 out；返回状态码。 */
int32_t cubby_image_default_limits(CubbyImageLimits *out);

/*
 * 取消句柄：create 失败返回 NULL。
 * trigger 可从任意线程并发调用（空指针忽略）；调用方必须保证它与 cancel_free 不并发，
 * 且句柄在使用期间保持存活。
 * cancel_free 释放句柄（空指针忽略）；每个非空句柄只能调用一次，不得二次释放；必须等
 * 所有 trigger 与所有传入该句柄的 FFI 调用都返回之后再调用，不得与它们并发。
 */
CubbyImageCancel *cubby_image_cancel_create(void);
void cubby_image_cancel_trigger(CubbyImageCancel *cancel);
void cubby_image_cancel_free(CubbyImageCancel *cancel);

/*
 * 释放输出缓冲并把结构清零；对 NULL / 已释放或全零结构安全（幂等）。重新使用同一非空
 * 输出结构前必须先调用本函数释放旧缓冲。
 */
void cubby_image_buffer_free(CubbyImageBuffer *buf);

/*
 * 缩略图：path 为 UTF-8 绝对路径（扩展名 png/jpg/jpeg/gif/bmp/webp），按源格式编码
 * （JPEG/PNG/GIF/BMP/WebP），保留 MIME 与 Pillow 兼容的等比取整，不放大。
 * max_width/max_height 必须为 1..=4096；quality 为 1..=100。
 */
int32_t cubby_image_thumbnail(const char *path,
                              uint32_t max_width,
                              uint32_t max_height,
                              uint8_t quality,
                              const CubbyImageLimits *limits,
                              const CubbyImageCancel *cancel,
                              CubbyImageBuffer *out);

/*
 * 文件头尺寸：校验路径、受支持格式与 max_file_bytes 后只解析文件头，不做整图解码。
 * 任一输出指针非空时入口先清零；若其中一个为 NULL 返回 invalid_argument，另一个已清零。
 * 失败时所有非空输出指针保持 0。
 */
int32_t cubby_image_dimensions(const char *path,
                               uint32_t *out_width,
                               uint32_t *out_height,
                               const CubbyImageLimits *limits);

/*
 * 64 位 dHash：成功把哈希写入 *out_hash（入口先清零）；与 Pillow 实现存在已知 1–4 bit
 * 差异，是桌面/Android 唯一运行时算法。解码前后/缩放前后响应取消。
 */
int32_t cubby_image_dhash(const char *path,
                          uint64_t *out_hash,
                          const CubbyImageLimits *limits,
                          const CubbyImageCancel *cancel);

/*
 * GIF → 无损 WebP：流式逐帧解码并立即送入编码器。
 * 多帧 GIF：输出带 ANIM 块的动画容器，保留有限/无限循环次数（0=无限）与逐帧时长；
 * 单帧 GIF：webp-animation/libwebp 输出静态无损 WebP（VP8L，无 VP8X/ANIM/ANMF），没有
 * loop/duration 语义，frames=1。
 * 输出上限使用 limits->max_animation_output_bytes（默认桌面 16 MiB / Android 8 MiB，
 * 独立于缩略图），在编码完成后检查，不是峰值内存上限。成功输出 mime=image/webp、frames=帧数。
 */
int32_t cubby_image_gif_to_webp(const char *path,
                                const CubbyImageLimits *limits,
                                const CubbyImageCancel *cancel,
                                CubbyImageBuffer *out);

/*
 * ugoira 帧序列 → 有损动画 WebP：
 *   frame_paths: frame_count 个 UTF-8 绝对路径（每帧为受支持格式图片）
 *   delays_ms:   与 frame_paths 等长的帧时长（毫秒，0 按 100 ms 处理）
 *   quality:     0.0..=100.0
 *   loop_count:  0..=65535（0 表示无限循环）
 * 逐帧读取/解码为不透明 RGBA（丢弃 alpha 值，与旧 Pillow convert("RGB") 兼容），立即送入
 * 编码器；一次只保留当前帧。帧数超过 limits->max_animation_frames 返回 too_large。
 * 每帧压缩大小只受 limits->max_animation_frame_bytes 约束（不受 max_file_bytes 约束）；
 * 输出上限在编码完成后检查，不是峰值内存上限。
 */
int32_t cubby_image_ugoira_to_webp(const char *const *frame_paths,
                                   size_t frame_count,
                                   const uint32_t *delays_ms,
                                   float quality,
                                   int32_t loop_count,
                                   const CubbyImageLimits *limits,
                                   const CubbyImageCancel *cancel,
                                   CubbyImageBuffer *out);

/*
 * 漫画条带重排：data/len 为任意受支持格式（PNG/JPEG/WebP/GIF/BMP）的压缩字节，
 * 按旧 jmcomic/Pillow 条带公式重排 RGB 行并输出 JPEG（4:4:4 baseline、标准 Huffman）。
 * segments 为 0..=256（0/1 不重排，仍重新编码 JPEG；height < segments 时等于原图）；
 * quality 为 1..=100。解码前按文件头尺寸预检；输出上限 limits->max_strip_output_bytes。
 */
int32_t cubby_image_reorder_strips(const uint8_t *data,
                                   size_t len,
                                   uint32_t segments,
                                   uint8_t quality,
                                   const CubbyImageLimits *limits,
                                   const CubbyImageCancel *cancel,
                                   CubbyImageBuffer *out);

#ifdef __cplusplus
}
#endif

#endif /* CUBBY_IMAGE_H */
