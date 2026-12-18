//! Shell 缩略图解码器（`shell_thumbnail`）。
//!
//! 通过 `SHCreateItemFromParsingName` 取 `IShellItem`，再取 `IShellItemImageFactory` 的
//! `GetImage` 得到 `HBITMAP`，用 GDI 读成 BGRA 后转 RGB8。`GetImage` 只按请求的边长返回
//! 一张缩略图，**不区分 seek**：对任意 seek 都返回同一张代表帧，结果里的 `seek` 字段是
//! 外层请求的那个值（Media Foundation 取不到帧时外层依次尝试 seeks，Shell 在第一个
//! seek 成功即返回）。
//!
//! COM 套间：`IShellItemImageFactory` 要求 STA，所以本解码器拥有一条独立的 STA 线程
//! （名字 `shell-thumbnail-sta`），线程启动时调用 `CoInitializeEx(COINIT_APARTMENTTHREADED)`，
//! 之后在循环里处理缩略图请求；线程退出时按初始化结果配对 `CoUninitialize`。线程启动或
//! COM 初始化失败只让 `is_available()` 返回 `false`，不影响其它解码器与解析。
//!
//! 容器覆盖：`.mp4` / `.mov` / `.wmv` / `.avi` / `.mkv` / `.webm`。Shell 缩略图由系统里
//! 已安装的缩略图处理程序决定：没有对应处理程序（例如未装 Web Media Extensions 时的
//! MKV / WebM）时 `GetImage` 失败，按 `frame_unavailable` 处理；FLV 不在能力表里。
//! 用 `SIIGBF_THUMBNAILONLY` 避免把文件图标当视频帧返回。

use std::ffi::c_void;
use std::mem::size_of;
use std::path::{Path, PathBuf};
use std::sync::mpsc::{self, RecvTimeoutError, Sender};
use std::sync::{Mutex, OnceLock};
use std::thread;
use std::time::{Duration, Instant};

use windows::Win32::Foundation::{RPC_E_CHANGED_MODE, SIZE};
use windows::Win32::Graphics::Gdi::{
    BI_RGB, BITMAP, BITMAPINFO, BITMAPINFOHEADER, DIB_RGB_COLORS, DeleteObject, GetDC, GetDIBits,
    GetObjectW, HBITMAP, HGDIOBJ, ReleaseDC,
};
use windows::Win32::System::Com::{
    COINIT_APARTMENTTHREADED, CoInitializeEx, CoUninitialize, IBindCtx,
};
use windows::Win32::UI::Shell::{
    IShellItem, IShellItemImageFactory, SHCreateItemFromParsingName, SIIGBF_THUMBNAILONLY,
};
use windows::core::{Interface, PCWSTR};

use crate::cancel::CancelToken;
use crate::decoder::{DecodeContext, RawFrame, VideoDecoder};
use crate::error::KernelResult;
use crate::limits::{MAX_FRAME_DIMENSION, MAX_FRAME_WIDTH};

use super::wide_null;

const CONTAINERS: &[&str] = &[".mp4", ".mov", ".wmv", ".avi", ".mkv", ".webm"];
/// `max_width == 0`（保持原始尺寸）时向 Shell 请求的边长；Shell 缩略图没有"原始尺寸"。
const DEFAULT_REQUEST_SIZE: u32 = 1024;
const WORKER_INIT_TIMEOUT: Duration = Duration::from_secs(5);
/// 等待 STA 线程应答时的轮询片长：让 `cancel` 最多在一个片长内生效。
const WAIT_SLICE: Duration = Duration::from_millis(50);

struct ShellRequest {
    path: PathBuf,
    max_width: u32,
    deadline: Instant,
    cancel: CancelToken,
    reply: Sender<Option<RawFrame>>,
}

/// 独立 STA 线程：持有请求发送端与该线程的 COM 初始化结果。
struct ShellWorker {
    available: bool,
    requests: Mutex<Sender<ShellRequest>>,
}

impl ShellWorker {
    fn start() -> Self {
        let (request_tx, request_rx) = mpsc::channel::<ShellRequest>();
        let (ready_tx, ready_rx) = mpsc::channel::<bool>();
        let spawned = thread::Builder::new()
            .name("shell-thumbnail-sta".to_string())
            .spawn(move || {
                // SAFETY: pvreserved 为 None；套间按 IShellItemImageFactory 的要求选 STA。
                let hr = unsafe { CoInitializeEx(None, COINIT_APARTMENTTHREADED) };
                let com_ready = hr.0 >= 0 || hr == RPC_E_CHANGED_MODE;
                let _ = ready_tx.send(com_ready);
                if !com_ready {
                    return;
                }
                while let Ok(request) = request_rx.recv() {
                    let result =
                        if request.cancel.is_cancelled() || Instant::now() >= request.deadline {
                            None
                        } else {
                            thumbnail_frame(&request.path, request.max_width)
                        };
                    let _ = request.reply.send(result);
                }
                if hr.0 >= 0 {
                    // SAFETY: 与上面的 CoInitializeEx 配对（S_OK / S_FALSE 都需要反初始化）。
                    unsafe { CoUninitialize() };
                }
            });
        let available = match spawned {
            Ok(_) => ready_rx.recv_timeout(WORKER_INIT_TIMEOUT).unwrap_or(false),
            Err(_) => false,
        };
        Self {
            available,
            requests: Mutex::new(request_tx),
        }
    }
}

pub(crate) struct ShellThumbnailDecoder {
    worker: OnceLock<ShellWorker>,
    forced: Option<bool>,
}

impl ShellThumbnailDecoder {
    pub(crate) fn new() -> Self {
        Self {
            worker: OnceLock::new(),
            forced: None,
        }
    }

    #[cfg(test)]
    pub(crate) fn with_availability(available: bool) -> Self {
        Self {
            worker: OnceLock::new(),
            forced: Some(available),
        }
    }

    fn available(&self) -> bool {
        if let Some(forced) = self.forced {
            return forced;
        }
        self.worker.get_or_init(ShellWorker::start).available
    }

    fn worker(&self) -> &ShellWorker {
        self.worker.get_or_init(ShellWorker::start)
    }
}

impl VideoDecoder for ShellThumbnailDecoder {
    fn name(&self) -> &'static str {
        "shell_thumbnail"
    }

    fn containers(&self) -> &'static [&'static str] {
        CONTAINERS
    }

    fn is_available(&self) -> bool {
        self.available()
    }

    fn decode_frame(
        &self,
        context: &DecodeContext<'_>,
        _seek: f64,
    ) -> KernelResult<Option<RawFrame>> {
        context.check_interrupt()?;
        if !self.available() {
            return Ok(None);
        }
        let worker = self.worker();
        let (reply_tx, reply_rx) = mpsc::channel::<Option<RawFrame>>();
        let request = ShellRequest {
            path: context.path.to_path_buf(),
            max_width: context.max_width,
            deadline: context.deadline,
            cancel: context.cancel.clone(),
            reply: reply_tx,
        };
        let sent = worker
            .requests
            .lock()
            .map(|sender| sender.send(request).is_ok())
            .unwrap_or(false);
        if !sent {
            return Ok(None);
        }
        loop {
            context.check_interrupt()?;
            let wait = context.remaining().min(WAIT_SLICE);
            if wait.is_zero() {
                return Ok(None);
            }
            match reply_rx.recv_timeout(wait) {
                Ok(frame) => return Ok(frame),
                Err(RecvTimeoutError::Timeout) => continue,
                Err(RecvTimeoutError::Disconnected) => return Ok(None),
            }
        }
    }
}

/// 在 STA 线程上取一张缩略图并转成 RGB8；任何一步失败都返回 `None`。
fn thumbnail_frame(path: &Path, max_width: u32) -> Option<RawFrame> {
    let wide = wide_null(path);
    // SAFETY: wide 是 NUL 结尾宽字符串；pbc 传 None 表示无绑定上下文。
    let item: IShellItem =
        unsafe { SHCreateItemFromParsingName(PCWSTR(wide.as_ptr()), None::<&IBindCtx>) }.ok()?;
    let factory: IShellItemImageFactory = item.cast().ok()?;
    let requested = if max_width == 0 {
        DEFAULT_REQUEST_SIZE
    } else {
        max_width.min(MAX_FRAME_WIDTH)
    }
    .max(1);
    let size = SIZE {
        cx: requested as i32,
        cy: requested as i32,
    };
    // SAFETY: size 是请求的方形包围盒；THUMBNAILONLY 表示只接受缩略图处理程序的结果，
    // 不接受文件图标。
    let bitmap = unsafe { factory.GetImage(size, SIIGBF_THUMBNAILONLY) }.ok()?;
    let frame = hbitmap_to_frame(bitmap);
    // SAFETY: bitmap 由 GetImage 返回，调用方负责释放；无论转换是否成功都要删除。
    let _ = unsafe { DeleteObject(HGDIOBJ(bitmap.0)) };
    frame
}

/// 把 `HBITMAP` 的像素用 GDI 读成 32 位 BGRA，再转成自顶向下的 RGB8。
fn hbitmap_to_frame(bitmap: HBITMAP) -> Option<RawFrame> {
    let mut info = BITMAP::default();
    // SAFETY: GetObjectW 把 BITMAP 结构写进本函数提供的缓冲区，大小与结构一致。
    let copied = unsafe {
        GetObjectW(
            HGDIOBJ(bitmap.0),
            size_of::<BITMAP>() as i32,
            Some(&mut info as *mut BITMAP as *mut c_void),
        )
    };
    if copied != size_of::<BITMAP>() as i32 || info.bmWidth <= 0 || info.bmHeight <= 0 {
        return None;
    }
    let width = u32::try_from(info.bmWidth).ok()?;
    let height = u32::try_from(info.bmHeight).ok()?;
    if width > MAX_FRAME_DIMENSION || height > MAX_FRAME_DIMENSION {
        return None;
    }
    let mut bmi = BITMAPINFO::default();
    bmi.bmiHeader.biSize = size_of::<BITMAPINFOHEADER>() as u32;
    bmi.bmiHeader.biWidth = info.bmWidth;
    // 负高度表示自顶向下存放，与 RawFrame 的行序一致。
    bmi.bmiHeader.biHeight = -info.bmHeight;
    bmi.bmiHeader.biPlanes = 1;
    bmi.bmiHeader.biBitCount = 32;
    bmi.bmiHeader.biCompression = BI_RGB.0;
    let mut buffer = vec![0u8; width as usize * height as usize * 4];
    // SAFETY: GetDC(None) 取屏幕 DC 用于 GetDIBits 的格式转换；用完配对 ReleaseDC。
    let hdc = unsafe { GetDC(None) };
    if hdc.0.is_null() {
        return None;
    }
    // SAFETY: bitmap 未被选入任何 DC，可以用 GetDIBits 读像素；buffer 容量按 32bpp 算足，
    // bmi 描述目标格式，DIB_RGB_COLORS 表示写入 RGB 值。
    let lines = unsafe {
        GetDIBits(
            hdc,
            bitmap,
            0,
            height,
            Some(buffer.as_mut_ptr().cast::<c_void>()),
            &mut bmi,
            DIB_RGB_COLORS,
        )
    };
    // SAFETY: 与上面的 GetDC 配对。
    let _ = unsafe { ReleaseDC(None, hdc) };
    if lines <= 0 {
        return None;
    }
    // 32bpp BI_RGB 的字节序是 B、G、R、A；丢弃 alpha。
    let mut pixels = Vec::with_capacity(width as usize * height as usize * 3);
    for pixel in buffer.chunks_exact(4) {
        pixels.extend_from_slice(&[pixel[2], pixel[1], pixel[0]]);
    }
    Some(RawFrame {
        pixels,
        width,
        height,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::error::ErrorCode;

    #[test]
    fn decoder_declares_expected_containers_and_forced_availability() {
        let decoder = ShellThumbnailDecoder::new();
        assert_eq!(decoder.name(), "shell_thumbnail");
        assert_eq!(
            decoder.containers(),
            &[".mp4", ".mov", ".wmv", ".avi", ".mkv", ".webm"]
        );
        assert!(
            !decoder.containers().contains(&".flv"),
            "FLV 是能力表声明的已知缺口"
        );
        assert!(!ShellThumbnailDecoder::with_availability(false).is_available());
        assert!(ShellThumbnailDecoder::with_availability(true).is_available());
    }

    #[test]
    fn cancelled_decode_stops_before_starting_the_sta_thread() {
        let token = CancelToken::new();
        token.cancel();
        let context = DecodeContext::new(Path::new("D:\\media\\clip.mp4"), 640, 3, &token);
        let decoder = ShellThumbnailDecoder::with_availability(true);
        let error = decoder.decode_frame(&context, 1.0).unwrap_err();
        assert_eq!(error.code, ErrorCode::Cancelled);
        assert!(
            decoder.worker.get().is_none(),
            "取消发生在进入 STA 线程之前，不应已启动线程"
        );
    }

    #[test]
    fn unavailable_decoder_returns_no_frame_without_touching_com() {
        let token = CancelToken::new();
        let context = DecodeContext::new(Path::new("D:\\media\\clip.mp4"), 640, 3, &token);
        let decoder = ShellThumbnailDecoder::with_availability(false);
        assert!(matches!(decoder.decode_frame(&context, 1.0), Ok(None)));
        assert!(decoder.worker.get().is_none());
    }

    #[test]
    fn forced_available_thumbnail_for_missing_file_yields_no_frame() {
        let token = CancelToken::new();
        let context = DecodeContext::new(
            Path::new("D:\\cubby-does-not-exist\\clip.mp4"),
            640,
            3,
            &token,
        );
        let decoder = ShellThumbnailDecoder::with_availability(true);
        // 真实路径：STA 线程启动、COM 初始化、SHCreateItemFromParsingName 失败 → Ok(None)。
        assert!(matches!(decoder.decode_frame(&context, 1.0), Ok(None)));
    }
}
