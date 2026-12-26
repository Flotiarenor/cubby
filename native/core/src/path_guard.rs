//! 路径契约与只读打开。
//!
//! 调用方只发送绝对路径；内核先校验形态（拒绝空路径、相对路径、含 NUL 的路径与
//! Windows 设备命名空间），再以只读方式打开，打开前后都用 `metadata` 确认为普通文件。
//! 目录、设备、FIFO、socket 返回 `not_a_file`；符号链接按目标判定；Windows 上普通
//! 路径在打开前补长路径前缀，UNC 路径按普通文件检查。内核不写媒体文件。

use std::fs::File;
use std::io::{Read, Seek, SeekFrom};
use std::path::PathBuf;

use crate::error::{ErrorCode, KernelError, KernelResult, map_io_error};

/// 已按路径契约打开的只读媒体文件。
#[derive(Debug)]
pub struct OpenedFile {
    file: File,
    len: u64,
}

impl OpenedFile {
    /// 文件字节数（打开后 `fstat` 的大小）。
    pub fn len(&self) -> u64 {
        self.len
    }

    pub fn is_empty(&self) -> bool {
        self.len == 0
    }

    /// 先校验形态：非空、不含 NUL、是绝对路径、不是 Windows 设备命名空间。
    pub fn validate_path(path: &str) -> KernelResult<()> {
        if path.is_empty() {
            return Err(KernelError::bad_request("path must not be empty"));
        }
        if path.contains('\0') {
            return Err(KernelError::bad_request("path must not contain NUL"));
        }
        if !std::path::Path::new(path).is_absolute() {
            return Err(KernelError::bad_request("path must be absolute"));
        }
        #[cfg(windows)]
        check_windows_namespace(path)?;
        Ok(())
    }

    /// 定位到绝对偏移，读取最多 `buf.len()` 字节；到 EOF 时返回实际读到的长度。
    pub fn read_up_to_at(&mut self, offset: u64, buf: &mut [u8]) -> KernelResult<usize> {
        self.seek_to(offset)?;
        let mut filled = 0;
        while filled < buf.len() {
            match self.file.read(&mut buf[filled..]) {
                Ok(0) => break,
                Ok(n) => filled += n,
                Err(error) if error.kind() == std::io::ErrorKind::Interrupted => continue,
                Err(error) => return Err(map_io_error("read", &error)),
            }
        }
        Ok(filled)
    }

    /// 读取恰好 `buf.len()` 字节；到 EOF 提前结束按 `parse_failed` 处理。
    pub fn read_exact_at(&mut self, offset: u64, buf: &mut [u8]) -> KernelResult<()> {
        self.seek_to(offset)?;
        self.read_exact_from(buf)
    }

    /// 从当前偏移读取恰好 `buf.len()` 字节；到 EOF 提前结束按 `parse_failed` 处理。
    pub fn read_exact_from(&mut self, buf: &mut [u8]) -> KernelResult<()> {
        let mut filled = 0;
        while filled < buf.len() {
            match self.file.read(&mut buf[filled..]) {
                Ok(0) => {
                    return Err(KernelError::parse_failed("unexpected end of file"));
                }
                Ok(n) => filled += n,
                Err(error) if error.kind() == std::io::ErrorKind::Interrupted => continue,
                Err(error) => return Err(map_io_error("read", &error)),
            }
        }
        Ok(())
    }

    pub fn seek_to(&mut self, offset: u64) -> KernelResult<()> {
        self.file
            .seek(SeekFrom::Start(offset))
            .map(|_| ())
            .map_err(|error| map_io_error("seek", &error))
    }

    /// 读取指定区间（必要时整段读入内存）；超过 `limit` 返回 `too_large`。
    pub fn read_range(
        &mut self,
        offset: u64,
        size: u64,
        limit: u64,
        what: &str,
    ) -> KernelResult<Vec<u8>> {
        if size > limit {
            return Err(KernelError::too_large(format!(
                "{what} is {size} bytes, exceeds the {limit}-byte limit"
            )));
        }
        let available = self.len.saturating_sub(offset).min(size);
        let mut buf = vec![0u8; available as usize];
        let read = self.read_up_to_at(offset, &mut buf)?;
        buf.truncate(read);
        Ok(buf)
    }
}

/// 校验形态后以只读方式打开普通文件；`max_bytes` 是调用方按操作选定的单文件上限。
pub fn open_media(path: &str, max_bytes: u64) -> KernelResult<OpenedFile> {
    OpenedFile::validate_path(path)?;
    let open_path = open_path_for(path);
    let metadata = std::fs::metadata(&open_path).map_err(|error| map_io_error("stat", &error))?;
    if !metadata.is_file() {
        return Err(KernelError::new(
            ErrorCode::NotAFile,
            "path is not a regular file",
        ));
    }
    if metadata.len() > max_bytes {
        return Err(KernelError::too_large(format!(
            "file is {} bytes, exceeds the {max_bytes}-byte limit",
            metadata.len()
        )));
    }
    let file = File::open(&open_path).map_err(|error| map_io_error("open", &error))?;
    let after = file
        .metadata()
        .map_err(|error| map_io_error("fstat", &error))?;
    if !after.is_file() {
        return Err(KernelError::new(
            ErrorCode::NotAFile,
            "path is not a regular file",
        ));
    }
    if after.len() > max_bytes {
        return Err(KernelError::too_large(format!(
            "file is {} bytes, exceeds the {max_bytes}-byte limit",
            after.len()
        )));
    }
    Ok(OpenedFile {
        file,
        len: after.len(),
    })
}

#[cfg(windows)]
fn check_windows_namespace(path: &str) -> KernelResult<()> {
    if path == r"\\." || path.starts_with(r"\\.\") {
        return Err(KernelError::bad_request(
            "Windows device namespace paths are not allowed",
        ));
    }
    if let Some(rest) = path.strip_prefix(r"\\?\") {
        // 扩展长度前缀只接受本机驱动器与 UNC 两种正常文件形态；`\\?\pipe\`、
        // `\\?\GLOBALROOT` 这类设备命名空间一律拒绝。
        let normal = rest.starts_with(r"UNC\") || {
            let bytes = rest.as_bytes();
            bytes.len() >= 3
                && bytes[0].is_ascii_alphabetic()
                && bytes[1] == b':'
                && (bytes[2] == b'\\' || bytes[2] == b'/')
        };
        if !normal {
            return Err(KernelError::bad_request(
                "Windows device namespace paths are not allowed",
            ));
        }
    }
    Ok(())
}

/// 把校验过的路径转成实际打开用的路径：Windows 上统一补长路径前缀，避免 MAX_PATH 限制。
#[cfg(windows)]
pub(crate) fn open_path_for(path: &str) -> PathBuf {
    let normalized = path.replace('/', "\\");
    if normalized.starts_with(r"\\?\") {
        return PathBuf::from(normalized);
    }
    if let Some(rest) = normalized.strip_prefix(r"\\") {
        return PathBuf::from(format!(r"\\?\UNC\{rest}"));
    }
    PathBuf::from(format!(r"\\?\{normalized}"))
}

#[cfg(not(windows))]
pub(crate) fn open_path_for(path: &str) -> PathBuf {
    PathBuf::from(path)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;

    fn temp_path(name: &str) -> PathBuf {
        let mut path = std::env::temp_dir();
        path.push(format!("cubby-kernel-test-{}-{name}", std::process::id()));
        path
    }

    #[test]
    fn rejects_empty_relative_and_nul_paths() {
        for path in ["", "relative/file.mp3", "file.mp3", "dir/../a.mp3"] {
            let error = OpenedFile::validate_path(path).unwrap_err();
            assert_eq!(error.code, ErrorCode::BadRequest, "path {path:?}");
        }
        let error = OpenedFile::validate_path("C:\\music\\a\0.mp3").unwrap_err();
        assert_eq!(error.code, ErrorCode::BadRequest);
        let error = OpenedFile::validate_path("/music/a\0.mp3").unwrap_err();
        assert_eq!(error.code, ErrorCode::BadRequest);
    }

    #[test]
    fn missing_absolute_path_is_not_found() {
        let path = temp_path("missing").to_string_lossy().into_owned();
        let error = open_media(&path, 1024).unwrap_err();
        assert_eq!(error.code, ErrorCode::NotFound);
    }

    #[test]
    fn directory_is_not_a_file() {
        let path = std::env::temp_dir().to_string_lossy().into_owned();
        let error = open_media(&path, 1024).unwrap_err();
        assert_eq!(error.code, ErrorCode::NotAFile);
    }

    #[test]
    fn opens_regular_files_and_enforces_the_size_limit() {
        let path = temp_path("regular");
        {
            let mut file = File::create(&path).unwrap();
            file.write_all(b"hello").unwrap();
        }
        let opened = open_media(&path.to_string_lossy(), 1024).unwrap();
        assert_eq!(opened.len(), 5);
        let error = open_media(&path.to_string_lossy(), 4).unwrap_err();
        assert_eq!(error.code, ErrorCode::TooLarge);
        let _ = std::fs::remove_file(&path);
    }

    #[cfg(windows)]
    #[test]
    fn rejects_windows_device_namespaces_but_runs_regular_paths_through() {
        let error = OpenedFile::validate_path(r"\\.\pipe\cubby").unwrap_err();
        assert_eq!(error.code, ErrorCode::BadRequest);
        let error = OpenedFile::validate_path(r"\\?\GLOBALROOT\Device\X").unwrap_err();
        assert_eq!(error.code, ErrorCode::BadRequest);
        assert!(OpenedFile::validate_path(r"\\?\C:\music\a.mp3").is_ok());
        assert!(OpenedFile::validate_path(r"\\?\UNC\server\share\a.mp3").is_ok());
        assert!(OpenedFile::validate_path(r"C:\music\a.mp3").is_ok());
        assert!(OpenedFile::validate_path(r"\\server\share\a.mp3").is_ok());
        assert!(OpenedFile::validate_path(r"\music\a.mp3").is_err());
        assert!(OpenedFile::validate_path(r"C:music\a.mp3").is_err());
    }

    #[cfg(windows)]
    #[test]
    fn windows_open_path_gets_the_long_path_prefix() {
        assert_eq!(
            open_path_for(r"C:\music\a.mp3"),
            PathBuf::from(r"\\?\C:\music\a.mp3")
        );
        assert_eq!(
            open_path_for(r"\\server\share\a.mp3"),
            PathBuf::from(r"\\?\UNC\server\share\a.mp3")
        );
        assert_eq!(
            open_path_for(r"\\?\C:\a.mp3"),
            PathBuf::from(r"\\?\C:\a.mp3")
        );
        assert_eq!(
            open_path_for("C:/music/a.mp3"),
            PathBuf::from(r"\\?\C:\music\a.mp3")
        );
    }

    #[cfg(unix)]
    #[test]
    fn character_device_is_not_a_file() {
        let path = std::path::Path::new("/dev/null");
        if path.exists() {
            let error = open_media("/dev/null", 1024).unwrap_err();
            assert_eq!(error.code, ErrorCode::NotAFile);
        }
    }
}
