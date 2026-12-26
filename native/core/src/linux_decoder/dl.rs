//! 最小 `dlopen` / `dlsym` 封装。
//!
//! Linux 解码器只在运行时按 soname 加载 GStreamer 的共享库，不在 `Cargo.toml` 里依赖它，
//! 二进制因此不会出现 GStreamer 的 `DT_NEEDED`：没有安装 GStreamer 的运行环境里内核照样
//! 启动，只是 `gstreamer` 解码器不可用。这里只链接 glibc 的 `libdl`（系统基础库），不链接
//! 任何 GStreamer 库。

use std::ffi::{CString, c_char, c_int, c_void};
use std::mem::size_of;

const RTLD_NOW: c_int = 2;
const RTLD_LOCAL: c_int = 0;

#[link(name = "dl")]
unsafe extern "C" {
    fn dlopen(filename: *const c_char, flags: c_int) -> *mut c_void;
    fn dlsym(handle: *mut c_void, symbol: *const c_char) -> *mut c_void;
}

/// 一个已打开的共享库句柄。
///
/// **故意没有 `Drop` 去 `dlclose`**：`gst_init` 之后 GStreamer 会保留全局状态与线程，库必须
/// 随进程存活。`Library` 被丢弃时只是丢掉句柄数值，`dlopen` 的映射计数不会减少，库保持
/// 加载直到进程退出；这一点由「本文件不调用 `dlclose`」保证，不依赖调用方记得 `forget`。
pub(super) struct Library {
    handle: *mut c_void,
}

impl Library {
    /// 按 soname 打开共享库；找不到或缺少依赖（`RTLD_NOW`）返回 `None`。
    pub(super) fn open(soname: &str) -> Option<Self> {
        let name = CString::new(soname).ok()?;
        // SAFETY: name 是 NUL 结尾字符串；RTLD_NOW 让缺符号在加载期暴露，按“不可用”处理。
        let handle = unsafe { dlopen(name.as_ptr(), RTLD_NOW | RTLD_LOCAL) };
        if handle.is_null() {
            None
        } else {
            Some(Self { handle })
        }
    }

    /// 取一个导出符号并转成 C ABI 函数指针；符号不存在返回 `None`。
    ///
    /// # Safety
    /// 调用方提供的 `T` 必须与符号真实的 C 签名一致，并且只在本库句柄保持打开期间使用。
    pub(super) unsafe fn symbol<T: Copy>(&self, name: &str) -> Option<T> {
        let name = CString::new(name).ok()?;
        // SAFETY: handle 由 open 得到；name 是 NUL 结尾字符串。
        let pointer = unsafe { dlsym(self.handle, name.as_ptr()) };
        if pointer.is_null() {
            return None;
        }
        assert_eq!(
            size_of::<T>(),
            size_of::<*mut c_void>(),
            "GStreamer 符号必须是指针大小的函数指针"
        );
        // SAFETY: dlsym 返回的地址按调用方约定的 T 解释；大小已核对为指针宽度。
        let function: T = unsafe { std::mem::transmute_copy(&pointer) };
        Some(function)
    }
}
