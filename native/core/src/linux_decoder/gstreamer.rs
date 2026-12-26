//! 通过 `dlopen` 动态加载的 GStreamer 解码路径（Linux）。
//!
//! 方案选择：**进程内动态加载 GStreamer C API**，而不是调用 `gst-launch-1.0` 子进程。
//! 理由是 `extract_frame` 需要按 `seeks` 顺序真正定位（`gst-launch-1.0` 没有 seek 能力），
//! 且解码结果必须走公共的 RGB8 + `finalize_frame` 路径；进程内 `playbin` + `appsink` 可以
//! 直接用 `gst_element_seek_simple` 定位，也不需要临时文件。共享库只在运行时按 soname
//! `dlopen`：`libgstreamer-1.0.so.0` 与 `libgstapp-1.0.so.0`，二进制没有 GStreamer 的
//! `DT_NEEDED`；编译不要求安装 GStreamer 开发包。
//!
//! 管线：用 `gst_element_factory_make` 建 `playbin`，用 `gst_parse_bin_from_description`
//! 建视频分支（`videoconvert ! video/x-raw,format=RGB ! appsink`），再用 `g_object_set`
//! 设置 `uri`、`video-sink`、`audio-sink`（`fakesink sync=false`，不接声音设备、不受时钟
//! 节拍）；`playbin` 的自动插拔（`decodebin`）负责按容器选择解复用器与解码器。之所以
//! 不用 `gst_parse_launch` 拼整条字符串，是因为带空格 / `!` 的嵌套 `video-sink` 描述在
//! 单个管线字符串里的引号规则与 `gst-launch` 的 argv 解析不同，实测会静默得到缺
//! `appsink` 的部分管线。每取一帧新建一条管线：PAUSED 等预滚 →
//! `gst_element_seek_simple(FLUSH | ACCURATE, 100ns)` → PLAYING →
//! `gst_app_sink_try_pull_sample` 按 100 ms 片等待（片间检查取消与单 seek 时间预算）→
//! 拿到样本后读宽高与 RGB 字节（行按 4 字节对齐时去填充）→ 释放样本、管线置 NULL 并释放。
//! 取不到帧（EOS、无法打开、无视频流、缓冲区布局不认识）返回 `Ok(None)`；取消返回
//! `cancelled`；尺寸超过像素上限返回 `too_large`。子进程与临时文件都不存在，也没有清理
//! 残留风险。
//!
//! 能力探测：两个库都要能 `dlopen`、全部符号都能 `dlsym` 到、`gst_init_check` 成功、核心元素
//! （`playbin`、`decodebin`、`videoconvert`、`appsink`、`fakesink`）都存在，否则整个解码器
//! 不可用；容器按对应解复用器工厂是否存在逐个声明（`qtdemux` → mp4/mov，`matroskademux`
//! → mkv/webm，`avidemux` → avi，`flvdemux` → flv，`asfdemux` → wmv）。缺解码器插件不在
//! 探测阶段判断：容器已声明但具体编码解不了时，按 `frame_unavailable` 返回。
//!
//! 进程环境：`GST_REGISTRY` 指向临时目录（按 uid 区分，位于用户缓存之外），并设置
//! `GST_REGISTRY_UPDATE=no`；这两个变量在 GLib 读环境之前设置，必须在创建线程与任何
//! GStreamer 调用之前完成（见 `prepare_environment` 与 `decoder::prepare_platform_environment`）。

use std::ffi::{CString, c_char, c_int, c_void};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};
use std::ptr::null_mut;
use std::sync::Mutex;
use std::time::Duration;

use crate::decoder::{DecodeContext, RawFrame};
use crate::error::{ErrorCode, KernelError, KernelResult};
use crate::limits::MAX_FRAME_DIMENSION;

use super::dl::Library;

const SINK_NAME: &str = "cubbysink";
const PLAYBIN_NAME: &str = "cubby-playbin";
const AUDIO_SINK_NAME: &str = "cubby-audio";
/// 视频分支描述：转 RGB 后进 appsink（单缓冲、丢弃旧帧、不同步到时钟）。
const VIDEO_SINK_DESCRIPTION: &str = "videoconvert ! video/x-raw,format=RGB ! appsink name=cubbysink max-buffers=1 drop=true sync=false";
/// 核心元素：缺任何一个都说明 GStreamer 安装不完整，整个解码器按不可用处理。
const CORE_ELEMENTS: [&str; 5] = [
    "playbin",
    "decodebin",
    "videoconvert",
    "appsink",
    "fakesink",
];
/// 容器 → 需要的解复用器工厂；能力表按工厂是否存在声明容器。
const CONTAINER_DEMUXERS: [(&str, &str); 7] = [
    (".mp4", "qtdemux"),
    (".mov", "qtdemux"),
    (".mkv", "matroskademux"),
    (".webm", "matroskademux"),
    (".avi", "avidemux"),
    (".flv", "flvdemux"),
    (".wmv", "asfdemux"),
];

const GST_STATE_NULL: c_int = 1;
const GST_STATE_PAUSED: c_int = 3;
const GST_STATE_PLAYING: c_int = 4;
const GST_STATE_CHANGE_FAILURE: c_int = 0;
const GST_STATE_CHANGE_ASYNC: c_int = 2;
const GST_FORMAT_TIME: c_int = 3;
const GST_SEEK_FLAG_FLUSH: c_int = 1;
const GST_SEEK_FLAG_ACCURATE: c_int = 2;
/// 拉样本的等待片：让取消在 100 ms 内生效。
const PULL_SLICE: Duration = Duration::from_millis(100);
/// 预滚等待片：同样按片检查取消与单 seek 时间预算。
const PREROLL_SLICE: Duration = Duration::from_millis(200);

/// GStreamer 1.x C API 的函数表；全部来自 `dlsym`，因此没有链接期依赖。
#[derive(Clone, Copy)]
struct Api {
    gst_init_check:
        unsafe extern "C" fn(*mut c_int, *mut *mut *mut c_char, *mut *mut c_void) -> c_int,
    gst_element_factory_make: unsafe extern "C" fn(*const c_char, *const c_char) -> *mut c_void,
    gst_parse_bin_from_description:
        unsafe extern "C" fn(*const c_char, c_int, *mut *mut c_void) -> *mut c_void,
    gst_object_ref_sink: unsafe extern "C" fn(*mut c_void) -> *mut c_void,
    g_object_set: unsafe extern "C" fn(*mut c_void, *const c_char, ...),
    gst_element_set_state: unsafe extern "C" fn(*mut c_void, c_int) -> c_int,
    gst_element_get_state: unsafe extern "C" fn(*mut c_void, *mut c_int, *mut c_int, u64) -> c_int,
    gst_element_seek_simple: unsafe extern "C" fn(*mut c_void, c_int, c_int, i64) -> c_int,
    gst_bin_get_by_name: unsafe extern "C" fn(*mut c_void, *const c_char) -> *mut c_void,
    gst_object_unref: unsafe extern "C" fn(*mut c_void),
    gst_element_factory_find: unsafe extern "C" fn(*const c_char) -> *mut c_void,
    gst_sample_get_caps: unsafe extern "C" fn(*mut c_void) -> *mut c_void,
    gst_sample_get_buffer: unsafe extern "C" fn(*mut c_void) -> *mut c_void,
    gst_sample_unref: unsafe extern "C" fn(*mut c_void),
    gst_caps_get_structure: unsafe extern "C" fn(*mut c_void, u32) -> *mut c_void,
    gst_structure_get_int: unsafe extern "C" fn(*mut c_void, *const c_char, *mut c_int) -> c_int,
    gst_buffer_get_size: unsafe extern "C" fn(*mut c_void) -> usize,
    gst_buffer_extract: unsafe extern "C" fn(*mut c_void, usize, *mut c_void, usize) -> usize,
    gst_app_sink_try_pull_sample: unsafe extern "C" fn(*mut c_void, u64) -> *mut c_void,
    gst_app_sink_is_eos: unsafe extern "C" fn(*mut c_void) -> c_int,
}

impl Api {
    /// 从已打开的库解析全部符号；缺任何一个返回 `None`（按不可用处理）。
    ///
    /// # Safety
    /// `core` / `app` / `gobject` 必须分别是 `libgstreamer-1.0.so.0`、`libgstapp-1.0.so.0`、
    /// `libgobject-2.0.so.0` 的有效句柄，且在函数表使用期间保持打开。
    unsafe fn load(core: &Library, app: &Library, gobject: &Library) -> Option<Self> {
        // SAFETY: 符号名与签名来自 GStreamer 1.x / GLib 的公开 C API；缺失符号直接判不可用。
        Some(Self {
            gst_init_check: unsafe { core.symbol("gst_init_check")? },
            gst_element_factory_make: unsafe { core.symbol("gst_element_factory_make")? },
            gst_parse_bin_from_description: unsafe {
                core.symbol("gst_parse_bin_from_description")?
            },
            gst_object_ref_sink: unsafe { core.symbol("gst_object_ref_sink")? },
            g_object_set: unsafe { gobject.symbol("g_object_set")? },
            gst_element_set_state: unsafe { core.symbol("gst_element_set_state")? },
            gst_element_get_state: unsafe { core.symbol("gst_element_get_state")? },
            gst_element_seek_simple: unsafe { core.symbol("gst_element_seek_simple")? },
            gst_bin_get_by_name: unsafe { core.symbol("gst_bin_get_by_name")? },
            gst_object_unref: unsafe { core.symbol("gst_object_unref")? },
            gst_element_factory_find: unsafe { core.symbol("gst_element_factory_find")? },
            gst_sample_get_caps: unsafe { core.symbol("gst_sample_get_caps")? },
            gst_sample_get_buffer: unsafe { core.symbol("gst_sample_get_buffer")? },
            gst_sample_unref: unsafe { core.symbol("gst_sample_unref")? },
            gst_caps_get_structure: unsafe { core.symbol("gst_caps_get_structure")? },
            gst_structure_get_int: unsafe { core.symbol("gst_structure_get_int")? },
            gst_buffer_get_size: unsafe { core.symbol("gst_buffer_get_size")? },
            gst_buffer_extract: unsafe { core.symbol("gst_buffer_extract")? },
            gst_app_sink_try_pull_sample: unsafe { app.symbol("gst_app_sink_try_pull_sample")? },
            gst_app_sink_is_eos: unsafe { app.symbol("gst_app_sink_is_eos")? },
        })
    }
}

/// 解码器就绪时的运行时：函数表 + 实际可用的容器矩阵。
pub(crate) struct Runtime {
    api: Api,
    containers: &'static [&'static str],
}

impl Runtime {
    pub(crate) fn containers(&self) -> &'static [&'static str] {
        self.containers
    }

    /// 尝试取一帧 RGB8；任何一步失败都按“该 seek 取不到帧”处理（`Ok(None)`）。
    pub(crate) fn decode_frame(
        &self,
        context: &DecodeContext<'_>,
        seek: f64,
    ) -> KernelResult<Option<RawFrame>> {
        let api = &self.api;
        let Some(pipeline) = self.open_pipeline(context.path) else {
            return Ok(None);
        };
        // 先置 PAUSED 让管线预滚；按 PREROLL_SLICE 分片等待，期间响应取消与单 seek 预算。
        // 状态切换超时（ASYNC 持续）不直接判失败：后面的 seek 与拉样本各有自己的等待。
        let _ = unsafe { (api.gst_element_set_state)(pipeline.element, GST_STATE_PAUSED) };
        let mut state: c_int = 0;
        let mut pending: c_int = 0;
        loop {
            context.check_interrupt()?;
            let wait = context.remaining().min(PREROLL_SLICE);
            if wait.is_zero() {
                break;
            }
            // SAFETY: element 是本次新建的管线；state/pending 是本函数持有的有效输出指针。
            let change = unsafe {
                (api.gst_element_get_state)(pipeline.element, &mut state, &mut pending, nanos(wait))
            };
            if change == GST_STATE_CHANGE_FAILURE {
                return Ok(None);
            }
            if change != GST_STATE_CHANGE_ASYNC {
                break;
            }
        }
        let position = seek_to_ns(seek);
        // SAFETY: pipeline.element 有效；位置为时间格式的 100ns 值；FLUSH|ACCURATE 与
        // Windows 解码器一致的“定位到请求位置”语义。
        let seeked = unsafe {
            (api.gst_element_seek_simple)(
                pipeline.element,
                GST_FORMAT_TIME,
                GST_SEEK_FLAG_FLUSH | GST_SEEK_FLAG_ACCURATE,
                position,
            )
        };
        if seeked == 0 {
            return Ok(None);
        }
        // SAFETY: 同上；PLAYING 后 appsink（sync=false）开始收帧。
        let playing = unsafe { (api.gst_element_set_state)(pipeline.element, GST_STATE_PLAYING) };
        if playing == GST_STATE_CHANGE_FAILURE {
            return Ok(None);
        }
        let sample = loop {
            context.check_interrupt()?;
            let remaining = context.remaining();
            if remaining.is_zero() {
                return Ok(None);
            }
            let slice = remaining.min(PULL_SLICE);
            // SAFETY: pipeline.sink 是 appsink 的 GstElement 指针（GstAppSink 的 ABI 指针相同）；
            // 超时前没有样本返回空指针。
            let sample = unsafe { (api.gst_app_sink_try_pull_sample)(pipeline.sink, nanos(slice)) };
            if !sample.is_null() {
                break sample;
            }
            // EOS（例如 seek 超出时长、或文件结束）立即按取不到帧处理，不空等到预算耗尽。
            // SAFETY: pipeline.sink 有效。
            if unsafe { (api.gst_app_sink_is_eos)(pipeline.sink) } != 0 {
                return Ok(None);
            }
            // 管线进入失败状态（例如容器 / 编码不支持）也要尽快返回。
            // SAFETY: 三个指针有效；超时 0 表示只查当前状态，不阻塞。
            let change = unsafe {
                (api.gst_element_get_state)(pipeline.element, &mut state, &mut pending, 0)
            };
            if change == GST_STATE_CHANGE_FAILURE {
                return Ok(None);
            }
        };
        // SAFETY: sample 非空且由 try_pull_sample 返回；读取完立即释放。
        let frame = unsafe { sample_to_frame(api, sample) };
        // SAFETY: 与 try_pull_sample 配对；sample 只释放一次。
        unsafe { (api.gst_sample_unref)(sample) };
        context.check_interrupt()?;
        frame
    }

    /// 建管线并取出 appsink；失败返回 `None`。
    ///
    /// 不用 `gst_parse_launch` 拼整条字符串（嵌套 `video-sink` 的引号语义在单字符串里不可靠），
    /// 而是分别创建 `playbin`、视频分支 bin 与 `fakesink`，再用 `g_object_set` 设属性。
    fn open_pipeline(&self, path: &Path) -> Option<Pipeline<'_>> {
        let api = &self.api;
        let uri = CString::new(file_uri(path)?).ok()?;
        let description = CString::new(VIDEO_SINK_DESCRIPTION).ok()?;
        let playbin_name = CString::new(PLAYBIN_NAME).ok()?;
        let sink_name = CString::new(SINK_NAME).ok()?;
        let audio_name = CString::new(AUDIO_SINK_NAME).ok()?;
        // SAFETY: 工厂名是 NUL 结尾字符串；返回的 playbin 为浮动引用，马上 ref_sink 成普通引用。
        let playbin =
            unsafe { (api.gst_element_factory_make)(c"playbin".as_ptr(), playbin_name.as_ptr()) };
        if playbin.is_null() {
            return None;
        }
        // SAFETY: playbin 非空；ref_sink 让本函数持有一个普通引用，Drop 时配对 unref。
        unsafe { (api.gst_object_ref_sink)(playbin) };
        // SAFETY: description 是 NUL 结尾字符串；error 传 NULL；ghost=1 让 bin 暴露 ghost pad。
        let sink_bin =
            unsafe { (api.gst_parse_bin_from_description)(description.as_ptr(), 1, null_mut()) };
        if sink_bin.is_null() {
            // SAFETY: 释放上面创建的 playbin。
            unsafe { (api.gst_object_unref)(playbin) };
            return None;
        }
        // SAFETY: sink_bin 非空；ref_sink 后本函数持有一个普通引用。
        unsafe { (api.gst_object_ref_sink)(sink_bin) };
        // SAFETY: sink_bin 是刚建的 bin，SINK_NAME 是其中 appsink 的名字；返回带引用。
        let sink = unsafe { (api.gst_bin_get_by_name)(sink_bin, sink_name.as_ptr()) };
        if sink.is_null() {
            // SAFETY: 释放本函数持有的 sink_bin 与 playbin。
            unsafe {
                (api.gst_object_unref)(sink_bin);
                (api.gst_object_unref)(playbin);
            }
            return None;
        }
        // SAFETY: 工厂名与名字都是 NUL 结尾字符串；返回的 fakesink 为浮动引用。
        let audio =
            unsafe { (api.gst_element_factory_make)(c"fakesink".as_ptr(), audio_name.as_ptr()) };
        if audio.is_null() {
            // SAFETY: 释放本函数持有的对象。
            unsafe {
                (api.gst_object_unref)(sink);
                (api.gst_object_unref)(sink_bin);
                (api.gst_object_unref)(playbin);
            }
            return None;
        }
        // SAFETY: audio 非空；ref_sink 后本函数持有一个普通引用。
        unsafe { (api.gst_object_ref_sink)(audio) };
        // SAFETY: 变参表以 NULL 结尾；属性名都是 NUL 结尾字符串；"uri" 传字符串指针，
        // "video-sink" / "audio-sink" 传 GstElement 指针；playbin 的属性设置会各自持有引用。
        unsafe {
            (api.g_object_set)(audio, c"sync".as_ptr(), 0i32, null_mut::<c_void>());
            (api.g_object_set)(
                playbin,
                c"uri".as_ptr(),
                uri.as_ptr(),
                c"video-sink".as_ptr(),
                sink_bin,
                c"audio-sink".as_ptr(),
                audio,
                null_mut::<c_void>(),
            );
            // playbin 已持有 sink_bin / audio 的引用，释放本函数自己的两份。
            (api.gst_object_unref)(sink_bin);
            (api.gst_object_unref)(audio);
        }
        Some(Pipeline {
            api,
            element: playbin,
            sink,
        })
    }
}

/// 一条本轮抽帧独占的 GStreamer 管线；`Drop` 保证置 NULL 并释放两个引用（含提前返回、
/// 取消和 `?` 传播的路径）。
struct Pipeline<'a> {
    api: &'a Api,
    element: *mut c_void,
    sink: *mut c_void,
}

impl Drop for Pipeline<'_> {
    fn drop(&mut self) {
        // SAFETY: element / sink 由 open_pipeline 创建，Drop 只执行一次；置 NULL 会同步停止
        // 管线线程对 appsink 的使用，再释放引用是安全的。
        unsafe {
            (self.api.gst_element_set_state)(self.element, GST_STATE_NULL);
            if !self.sink.is_null() {
                (self.api.gst_object_unref)(self.sink);
            }
            if !self.element.is_null() {
                (self.api.gst_object_unref)(self.element);
            }
        }
    }
}

/// 探测 GStreamer：库、符号、`gst_init_check`、核心元素与容器解复用器都要齐。
pub(crate) fn probe() -> Option<Runtime> {
    let core = Library::open("libgstreamer-1.0.so.0")?;
    let app = Library::open("libgstapp-1.0.so.0")?;
    let gobject = Library::open("libgobject-2.0.so.0")?;
    // SAFETY: 三个句柄分别按 soname 打开；函数表签名与 GStreamer 1.x / GLib 一致。
    let api = unsafe { Api::load(&core, &app, &gobject) }?;
    // 句柄在函数返回时按值丢弃，但 Library 没有 Drop、本文件也不调用 dlclose：三个库保持
    // 加载到进程退出（GStreamer 初始化后不能再卸载）。
    // SAFETY: gst_init_check 允许三个参数都为 NULL；它可重复调用（幂等），初始化失败返回
    // 0（FALSE）而不是中止进程，从而让 sidecar 在无视频解码时保持存活。
    let initialized = unsafe { (api.gst_init_check)(null_mut(), null_mut(), null_mut()) };
    if initialized == 0 {
        return None;
    }
    for element in CORE_ELEMENTS {
        if !factory_exists(&api, element) {
            return None;
        }
    }
    let mut containers: Vec<&'static str> = Vec::new();
    for (ext, demuxer) in CONTAINER_DEMUXERS {
        if factory_exists(&api, demuxer) {
            containers.push(ext);
        }
    }
    if containers.is_empty() {
        return None;
    }
    // 每次探测泄漏一个很小的容器切片，换 `containers()` 的 `&'static [&'static str]` 返回；
    // 探测每个进程只成功一次（调用方用 OnceLock 缓存）。
    let containers: &'static [&'static str] = Box::leak(containers.into_boxed_slice());
    Some(Runtime { api, containers })
}

fn factory_exists(api: &Api, name: &str) -> bool {
    let Ok(name) = CString::new(name) else {
        return false;
    };
    // SAFETY: name 是 NUL 结尾字符串；返回的工厂引用归调用方，本函数随后释放。
    let factory = unsafe { (api.gst_element_factory_find)(name.as_ptr()) };
    if factory.is_null() {
        return false;
    }
    // SAFETY: factory 非空且归调用方所有；GstElementFactory 是 GstObject 子类。
    unsafe { (api.gst_object_unref)(factory) };
    true
}

/// 由本进程创建并负责清理的 registry 路径；调用方自己设置了 `GST_REGISTRY` 时保持 `None`。
static REGISTRY_OWNED: Mutex<Option<PathBuf>> = Mutex::new(None);

/// 设置 GStreamer registry 的进程环境：临时目录下的**每进程独立文件** + 关闭更新。
///
/// 只在进程早期、尚未创建线程且未调用任何 GStreamer API 时调用（CLI 入口在构建注册表与
/// 线程池之前调用 `decoder::prepare_platform_environment()`）。已经由调用方设置的环境变量
/// 不覆盖，便于诊断与 CI 显式控制；也不登记清理（由调用方负责）。
///
/// 用每进程独立路径（含 pid）而不是固定的按 uid 缓存：GStreamer 的 registry 会缓存插件
/// 清单，固定缓存文件在用户安装新插件后不会自动失效（实测：装 `gstreamer1.0-plugins-bad`
/// 后旧 registry 仍看不到 `h264parse`）；每进程重新扫描保证能力表与当前安装一致。代价是
/// 每次启动多一次插件扫描（GStreamer 1.20 在本机约 0.2–0.5 秒，只在内核首次探测时发生）。
pub(super) fn prepare_environment() {
    if std::env::var_os("GST_REGISTRY").is_none() {
        let path = default_registry_path();
        // 同 pid 的上一个进程若异常退出可能留下同名文件；先删掉，保证从当前插件重新扫描。
        let _ = std::fs::remove_file(&path);
        // SAFETY: 本函数约定在创建线程前调用（见函数文档）；此处没有并发读写环境变量的线程。
        unsafe { std::env::set_var("GST_REGISTRY", &path) };
        if let Ok(mut owned) = REGISTRY_OWNED.lock() {
            *owned = Some(path);
        }
    }
    if std::env::var_os("GST_REGISTRY_UPDATE").is_none() {
        // SAFETY: 同上。
        unsafe { std::env::set_var("GST_REGISTRY_UPDATE", "no") };
    }
}

/// 删除本进程在临时目录生成的 registry 文件（GStreamer 在首次扫描后仍会写出一次）；由
/// `decoder::cleanup_platform_environment()` 在进程退出前调用。失败忽略。
pub(super) fn cleanup_environment() {
    let path = REGISTRY_OWNED
        .lock()
        .ok()
        .and_then(|mut owned| owned.take());
    if let Some(path) = path {
        let _ = std::fs::remove_file(path);
    }
}

/// 默认 registry 路径：临时目录下按 uid + pid 区分的文件（不进入 `~/.cache/gstreamer-1.0`）。
fn default_registry_path() -> PathBuf {
    let uid = std::fs::metadata("/proc/self")
        .map(|meta| meta.uid())
        .unwrap_or(0);
    std::env::temp_dir().join(format!(
        "cubby-kernel-gst-registry-{uid}-{}.bin",
        std::process::id()
    ))
}

/// 把绝对路径编码成 `file://` URI：非保留字节按 %XX 转义（含空格、`#`、`%`、非 ASCII 与
/// 非 UTF-8 字节），这样管线描述里不会出现空白或引号。相对路径返回 `None`。
fn file_uri(path: &Path) -> Option<String> {
    let bytes = path.as_os_str().as_bytes();
    if bytes.first() != Some(&b'/') {
        return None;
    }
    let mut uri = String::from("file://");
    for &byte in bytes {
        if byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'.' | b'_' | b'~' | b'/') {
            uri.push(char::from(byte));
        } else {
            const HEX: &[u8; 16] = b"0123456789ABCDEF";
            uri.push('%');
            uri.push(char::from(HEX[usize::from(byte >> 4)]));
            uri.push(char::from(HEX[usize::from(byte & 0x0F)]));
        }
    }
    Some(uri)
}

/// seek（秒）换算成 GStreamer 的 100ns 时间单位；负值归零，极大值饱和到 i64 上限。
fn seek_to_ns(seconds: f64) -> i64 {
    (seconds.max(0.0) * 1_000_000_000.0).clamp(0.0, i64::MAX as f64) as i64
}

/// `Duration` 换算成纳秒；超过 u64 上限时饱和。
fn nanos(duration: Duration) -> u64 {
    u64::try_from(duration.as_nanos()).unwrap_or(u64::MAX)
}

/// RGB 缓冲区的行布局：紧排，或每行按 4 字节对齐（GStreamer 的 RGB 行跨度是 4 的倍数）。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum RgbLayout {
    Tight,
    RowPadded { row_bytes: usize, packed_row: usize },
}

impl RgbLayout {
    /// 依据宽、高与缓冲区字节数判定布局；对不上任何已知布局返回 `None`。
    fn detect(width: u32, height: u32, size: usize) -> Option<Self> {
        if width == 0 || height == 0 {
            return None;
        }
        let packed_row = usize::try_from(width).ok()?.checked_mul(3)?;
        let height = usize::try_from(height).ok()?;
        let tight = packed_row.checked_mul(height)?;
        if size == tight {
            return Some(Self::Tight);
        }
        let row_bytes = packed_row.checked_add(3)? & !3;
        if row_bytes != packed_row && row_bytes.checked_mul(height)? == size {
            return Some(Self::RowPadded {
                row_bytes,
                packed_row,
            });
        }
        None
    }

    /// 去掉行尾填充，得到紧排的 RGB8 像素。
    fn pack(self, bytes: Vec<u8>) -> Vec<u8> {
        match self {
            Self::Tight => bytes,
            Self::RowPadded {
                row_bytes,
                packed_row,
            } => {
                let mut pixels = Vec::with_capacity(packed_row * (bytes.len() / row_bytes));
                for row in bytes.chunks_exact(row_bytes) {
                    pixels.extend_from_slice(&row[..packed_row]);
                }
                pixels
            }
        }
    }
}

/// 把 appsink 样本转成 RGB8 原始帧；宽度 / 高度超像素上限返回 `too_large`。
///
/// # Safety
/// `sample` 必须是非空的 GstSample 指针，且在函数返回前保持有效。
unsafe fn sample_to_frame(api: &Api, sample: *mut c_void) -> KernelResult<Option<RawFrame>> {
    // SAFETY: sample 有效；下面返回的 caps / structure / buffer 都在 sample 未释放期间有效。
    let caps = unsafe { (api.gst_sample_get_caps)(sample) };
    if caps.is_null() {
        return Ok(None);
    }
    // SAFETY: caps 有效且至少有一个结构（RGB 固定视频格式只有一个）。
    let structure = unsafe { (api.gst_caps_get_structure)(caps, 0) };
    if structure.is_null() {
        return Ok(None);
    }
    let mut width: c_int = 0;
    let mut height: c_int = 0;
    // SAFETY: structure 有效；c"width"/c"height" 是 NUL 结尾字符串；输出指针有效。
    let has_width =
        unsafe { (api.gst_structure_get_int)(structure, c"width".as_ptr(), &mut width) };
    let has_height =
        unsafe { (api.gst_structure_get_int)(structure, c"height".as_ptr(), &mut height) };
    if has_width == 0 || has_height == 0 {
        return Ok(None);
    }
    let (Ok(width), Ok(height)) = (u32::try_from(width), u32::try_from(height)) else {
        return Ok(None);
    };
    if width == 0 || height == 0 {
        return Ok(None);
    }
    if width > MAX_FRAME_DIMENSION || height > MAX_FRAME_DIMENSION {
        return Err(KernelError::new(
            ErrorCode::TooLarge,
            "decoded frame exceeds the pixel limit",
        ));
    }
    // SAFETY: sample 有效。
    let buffer = unsafe { (api.gst_sample_get_buffer)(sample) };
    if buffer.is_null() {
        return Ok(None);
    }
    // SAFETY: buffer 有效。
    let size = unsafe { (api.gst_buffer_get_size)(buffer) };
    let Some(layout) = RgbLayout::detect(width, height, size) else {
        return Ok(None);
    };
    let mut bytes = vec![0u8; size];
    // SAFETY: bytes 至少 size 字节；offset 0 + size 不越界。
    let copied =
        unsafe { (api.gst_buffer_extract)(buffer, 0, bytes.as_mut_ptr().cast::<c_void>(), size) };
    if copied != size {
        return Ok(None);
    }
    Ok(Some(RawFrame {
        pixels: layout.pack(bytes),
        width,
        height,
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn file_uri_escapes_special_bytes_and_requires_absolute_paths() {
        assert_eq!(
            file_uri(Path::new("/tmp/clip.mp4")).as_deref(),
            Some("file:///tmp/clip.mp4")
        );
        assert_eq!(
            file_uri(Path::new("/tmp/a b#c%20?d.mp4")).as_deref(),
            Some("file:///tmp/a%20b%23c%2520%3Fd.mp4")
        );
        assert_eq!(
            file_uri(Path::new("/媒体/片 1.mp4")).as_deref(),
            Some("file:///%E5%AA%92%E4%BD%93/%E7%89%87%201.mp4")
        );
        // 非 UTF-8 字节也按字节转义，URI 始终是合法 ASCII。
        let bytes = [b'/', b't', b'm', b'p', b'/', 0xFF, b'.', b'm', b'p', b'4'];
        let path = Path::new(std::ffi::OsStr::from_bytes(&bytes));
        assert_eq!(file_uri(path).as_deref(), Some("file:///tmp/%FF.mp4"));
        assert!(file_uri(Path::new("relative/clip.mp4")).is_none());
        assert!(file_uri(Path::new("")).is_none());
    }

    #[test]
    fn video_sink_description_pins_rgb_appsink_without_display_sink() {
        assert!(
            VIDEO_SINK_DESCRIPTION.starts_with("videoconvert ! video/x-raw,format=RGB ! appsink")
        );
        assert!(VIDEO_SINK_DESCRIPTION.contains("name=cubbysink"));
        assert!(VIDEO_SINK_DESCRIPTION.contains("max-buffers=1"));
        assert!(VIDEO_SINK_DESCRIPTION.contains("drop=true"));
        assert!(VIDEO_SINK_DESCRIPTION.contains("sync=false"));
        assert!(
            !VIDEO_SINK_DESCRIPTION.contains("xvimagesink")
                && !VIDEO_SINK_DESCRIPTION.contains("autovideosink")
                && !VIDEO_SINK_DESCRIPTION.contains("glimagesink"),
            "不能创建窗口或依赖显示系统"
        );
    }

    #[test]
    fn seek_to_ns_converts_and_clamps() {
        assert_eq!(seek_to_ns(0.0), 0);
        assert_eq!(seek_to_ns(1.5), 1_500_000_000);
        assert_eq!(seek_to_ns(10.0), 10_000_000_000);
        assert_eq!(seek_to_ns(-3.0), 0);
        assert_eq!(seek_to_ns(f64::INFINITY), i64::MAX);
    }

    #[test]
    fn nanoseconds_are_saturated_from_duration() {
        assert_eq!(nanos(Duration::from_millis(100)), 100_000_000);
        assert_eq!(nanos(Duration::ZERO), 0);
    }

    #[test]
    fn rgb_layout_detects_tight_and_row_padded_buffers() {
        // 640×360：行宽 1920 本身就是 4 的倍数，缓冲紧排。
        assert_eq!(
            RgbLayout::detect(640, 360, 640 * 360 * 3),
            Some(RgbLayout::Tight)
        );
        // 5×3：每行 15 字节，GStreamer 的 RGB 行按 4 字节对齐为 16，缓冲区 48 字节。
        assert_eq!(
            RgbLayout::detect(5, 3, 48),
            Some(RgbLayout::RowPadded {
                row_bytes: 16,
                packed_row: 15
            })
        );
        assert_eq!(RgbLayout::detect(4, 2, 24), Some(RgbLayout::Tight));
        assert_eq!(
            RgbLayout::detect(5, 3, 45),
            Some(RgbLayout::Tight),
            "紧排缓冲也可接受"
        );
        assert_eq!(RgbLayout::detect(5, 3, 47), None);
        assert_eq!(RgbLayout::detect(0, 3, 0), None);
    }

    #[test]
    fn rgb_layout_pack_strips_row_padding() {
        let padded = vec![
            1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 0xEE, 21, 22, 23, 24, 25, 26, 27,
            28, 29, 30, 31, 32, 33, 34, 35, 0xEE,
        ];
        let layout = RgbLayout::RowPadded {
            row_bytes: 16,
            packed_row: 15,
        };
        let packed = layout.pack(padded);
        assert_eq!(packed.len(), 30);
        assert_eq!(
            packed[..15],
            [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15]
        );
        assert_eq!(
            packed[15..],
            [21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35]
        );
        let tight = vec![1, 2, 3, 4];
        assert_eq!(RgbLayout::Tight.pack(tight.clone()), tight);
    }

    #[test]
    fn default_registry_path_stays_in_temp_dir_and_is_per_process() {
        let path = default_registry_path();
        assert!(path.starts_with(std::env::temp_dir()));
        let name = path
            .file_name()
            .and_then(|name| name.to_str())
            .unwrap_or("");
        assert!(name.starts_with("cubby-kernel-gst-registry-"));
        assert!(
            name.ends_with(&format!("-{}.bin", std::process::id())),
            "registry 文件名要带 pid，避免沿用旧缓存：{name}"
        );
        assert!(name.ends_with(".bin"));
        assert!(!path.to_string_lossy().contains(".cache"));
    }
}
