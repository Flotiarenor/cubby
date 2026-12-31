use std::io;
use std::path::Path;
use std::sync::Arc;

use cubby_net_core::ipc;
use serde_json::Value;
use tokio::io::{AsyncBufRead, AsyncBufReadExt, AsyncRead, AsyncWrite, AsyncWriteExt, BufReader};

#[cfg(windows)]
use windows_sys::Win32::Foundation::LocalFree;
#[cfg(windows)]
use windows_sys::Win32::Security::Authorization::{
    ConvertStringSecurityDescriptorToSecurityDescriptorW, SDDL_REVISION_1,
};
#[cfg(windows)]
use windows_sys::Win32::Security::{PSECURITY_DESCRIPTOR, SECURITY_ATTRIBUTES};

#[cfg(windows)]
const PIPE_SECURITY_SDDL: &str = "D:(A;;GA;;;SY)(A;;GA;;;BA)(A;;GRGW;;;IU)";

#[cfg(windows)]
struct LocalSecurityDescriptor {
    raw: PSECURITY_DESCRIPTOR,
}

#[cfg(windows)]
impl LocalSecurityDescriptor {
    fn from_sddl(sddl: &str) -> io::Result<Self> {
        let wide: Vec<u16> = sddl.encode_utf16().chain(std::iter::once(0)).collect();
        let mut raw: PSECURITY_DESCRIPTOR = std::ptr::null_mut();
        let ok = unsafe {
            ConvertStringSecurityDescriptorToSecurityDescriptorW(
                wide.as_ptr(),
                SDDL_REVISION_1,
                &mut raw,
                std::ptr::null_mut(),
            )
        };
        if ok == 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(Self { raw })
    }
}

#[cfg(windows)]
impl Drop for LocalSecurityDescriptor {
    fn drop(&mut self) {
        if !self.raw.is_null() {
            let _ = unsafe { LocalFree(self.raw) };
        }
    }
}

pub async fn serve(path: &Path, controller: Arc<dyn ipc::TunnelController>) -> io::Result<()> {
    #[cfg(windows)]
    {
        serve_windows(path, controller).await
    }
    #[cfg(unix)]
    {
        serve_unix(path, controller).await
    }
    #[cfg(not(any(windows, unix)))]
    {
        let _ = (path, controller);
        Err(io::Error::new(
            io::ErrorKind::Unsupported,
            "unsupported platform",
        ))
    }
}

#[cfg(windows)]
async fn serve_windows(path: &Path, controller: Arc<dyn ipc::TunnelController>) -> io::Result<()> {
    use tokio::net::windows::named_pipe::ServerOptions;

    let descriptor = LocalSecurityDescriptor::from_sddl(PIPE_SECURITY_SDDL)?;
    let mut attributes = SECURITY_ATTRIBUTES {
        nLength: std::mem::size_of::<SECURITY_ATTRIBUTES>() as u32,
        lpSecurityDescriptor: descriptor.raw,
        bInheritHandle: 0,
    };
    let attributes_ptr = std::ptr::addr_of_mut!(attributes).cast::<std::ffi::c_void>();
    let pipe_name = path.as_os_str().to_os_string();
    let mut options = ServerOptions::new();
    options
        .first_pipe_instance(true)
        .reject_remote_clients(true);
    let mut server = unsafe {
        options.create_with_security_attributes_raw(pipe_name.as_os_str(), attributes_ptr)?
    };
    loop {
        server.connect().await?;
        let connected = server;
        let mut next_options = ServerOptions::new();
        next_options.reject_remote_clients(true);
        server = unsafe {
            next_options
                .create_with_security_attributes_raw(pipe_name.as_os_str(), attributes_ptr)?
        };
        let controller = Arc::clone(&controller);
        tokio::spawn(async move {
            let _ = handle_connection(connected, controller).await;
        });
    }
}

#[cfg(unix)]
fn check_unix_peer_cred(stream: &tokio::net::UnixStream) -> Result<(), ipc::IpcError> {
    let cred = stream.peer_cred().map_err(|e| {
        ipc::IpcError::new(
            ipc::ErrorCode::IpcUnauthorized,
            format!("SO_PEERCRED failed: {e}"),
        )
    })?;
    let server_uid = std::fs::metadata("/proc/self")
        .map(|m| {
            use std::os::unix::fs::MetadataExt;
            m.uid()
        })
        .unwrap_or(0);
    if cred.uid() == 0 || cred.uid() == server_uid {
        Ok(())
    } else {
        Err(ipc::IpcError::new(
            ipc::ErrorCode::IpcUnauthorized,
            format!("unauthorized caller uid {}", cred.uid()),
        ))
    }
}

#[cfg(unix)]
async fn serve_unix(path: &Path, controller: Arc<dyn ipc::TunnelController>) -> io::Result<()> {
    use std::os::unix::fs::PermissionsExt;

    if let Some(parent) = path
        .parent()
        .filter(|parent| !parent.as_os_str().is_empty())
    {
        std::fs::create_dir_all(parent)?;
    }
    match std::fs::remove_file(path) {
        Ok(()) => {}
        Err(error) if error.kind() == io::ErrorKind::NotFound => {}
        Err(error) => return Err(error),
    }
    let listener = tokio::net::UnixListener::bind(path)?;
    std::fs::set_permissions(path, std::fs::Permissions::from_mode(0o600))?;
    loop {
        let (mut stream, _) = listener.accept().await?;
        if let Err(unauth) = check_unix_peer_cred(&stream) {
            let resp = ipc::Response::error(Value::Null, unauth);
            let _ = write_response(&mut stream, &resp, false).await;
            continue;
        }
        let controller = Arc::clone(&controller);
        tokio::spawn(async move {
            let _ = handle_connection(stream, controller).await;
        });
    }
}

async fn handle_connection<S>(
    stream: S,
    controller: Arc<dyn ipc::TunnelController>,
) -> io::Result<()>
where
    S: AsyncRead + AsyncWrite + Unpin + Send + 'static,
{
    let (read_half, mut write_half) = tokio::io::split(stream);
    let mut reader = BufReader::new(read_half);
    loop {
        // Auto-detect framing: 4-byte BE length prefix (<= 2 MiB always starts with 0x00)
        // vs newline-delimited UTF-8 JSON (starts with '{' or whitespace).
        let first_byte = {
            let buf = reader.fill_buf().await?;
            if buf.is_empty() {
                break;
            }
            buf[0]
        };
        if first_byte == 0x00 {
            let mut len_buf = [0u8; 4];
            tokio::io::AsyncReadExt::read_exact(&mut reader, &mut len_buf).await?;
            let frame_len = u32::from_be_bytes(len_buf) as usize;
            if frame_len == 0 || frame_len > ipc::MAX_LINE_BYTES {
                let response = ipc::Response::error(
                    Value::Null,
                    ipc::IpcError::new(
                        ipc::ErrorCode::BadRequest,
                        "request frame exceeds 2 MiB limit",
                    ),
                );
                write_response(&mut write_half, &response, true).await?;
                break;
            }
            let mut payload = vec![0u8; frame_len];
            tokio::io::AsyncReadExt::read_exact(&mut reader, &mut payload).await?;
            let response = process_line(&payload, controller.as_ref()).await;
            write_response(&mut write_half, &response, true).await?;
            continue;
        }
        match read_line_limited(&mut reader, ipc::MAX_LINE_BYTES).await? {
            LineOutcome::Eof => break,
            LineOutcome::TooLong => {
                let response = ipc::Response::error(
                    Value::Null,
                    ipc::IpcError::new(
                        ipc::ErrorCode::BadRequest,
                        "request line exceeds 2 MiB limit",
                    ),
                );
                write_response(&mut write_half, &response, false).await?;
            }
            LineOutcome::Line(line) => {
                let response = process_line(&line, controller.as_ref()).await;
                write_response(&mut write_half, &response, false).await?;
            }
        }
    }
    Ok(())
}

async fn process_line(line: &[u8], controller: &dyn ipc::TunnelController) -> ipc::Response {
    let text = match std::str::from_utf8(line) {
        Ok(text) => text,
        Err(error) => {
            return ipc::Response::error(
                Value::Null,
                ipc::IpcError::new(
                    ipc::ErrorCode::BadRequest,
                    format!("invalid UTF-8: {error}"),
                ),
            );
        }
    };
    match ipc::parse_request_line(text) {
        Ok(request) => ipc::dispatch(controller, request).await,
        Err(error) => ipc::Response::error(Value::Null, error),
    }
}

async fn write_response<W: AsyncWrite + Unpin>(
    writer: &mut W,
    response: &ipc::Response,
    length_prefixed: bool,
) -> io::Result<()> {
    let mut data = serde_json::to_vec(response).map_err(io::Error::other)?;
    if length_prefixed {
        let len = (data.len() as u32).to_be_bytes();
        writer.write_all(&len).await?;
        writer.write_all(&data).await?;
    } else {
        data.push(b'\n');
        writer.write_all(&data).await?;
    }
    writer.flush().await?;
    Ok(())
}

enum LineOutcome {
    Line(Vec<u8>),
    TooLong,
    Eof,
}

async fn read_line_limited<R: AsyncBufRead + Unpin>(
    reader: &mut R,
    limit: usize,
) -> io::Result<LineOutcome> {
    let mut line = Vec::new();
    let mut too_long = false;
    loop {
        let available = reader.fill_buf().await?;
        if available.is_empty() {
            if too_long {
                return Ok(LineOutcome::TooLong);
            }
            if line.is_empty() {
                return Ok(LineOutcome::Eof);
            }
            return Ok(LineOutcome::Line(line));
        }
        let newline = available.iter().position(|byte| *byte == b'\n');
        let (consume, chunk_len) = match newline {
            Some(position) => (position + 1, position),
            None => (available.len(), available.len()),
        };
        if !too_long {
            if line.len() + chunk_len > limit {
                too_long = true;
                line.clear();
            } else {
                line.extend_from_slice(&available[..chunk_len]);
            }
        }
        reader.consume(consume);
        if newline.is_some() {
            if too_long {
                return Ok(LineOutcome::TooLong);
            }
            if line.last() == Some(&b'\r') {
                line.pop();
            }
            return Ok(LineOutcome::Line(line));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn line_reader_enforces_limit_and_handles_crlf() {
        let data: &[u8] = b"{\"a\":1}\r\n";
        let mut reader = BufReader::new(data);
        match read_line_limited(&mut reader, 1024).await.expect("read") {
            LineOutcome::Line(line) => assert_eq!(line, b"{\"a\":1}"),
            _ => panic!("expected a line"),
        }
        assert!(matches!(
            read_line_limited(&mut reader, 1024).await.expect("read"),
            LineOutcome::Eof
        ));

        let huge: &[u8] = b"aaaaaaaaaaaaaaaaaaaaaaaaa\n";
        let mut reader = BufReader::new(huge);
        assert!(matches!(
            read_line_limited(&mut reader, 8).await.expect("read"),
            LineOutcome::TooLong
        ));
    }
}
