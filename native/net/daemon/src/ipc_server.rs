use std::io;
use std::path::Path;
use std::sync::Arc;

use cubby_net_core::ipc;
use serde_json::Value;
use tokio::io::{AsyncBufRead, AsyncBufReadExt, AsyncRead, AsyncWrite, AsyncWriteExt, BufReader};

#[cfg(windows)]
use std::os::windows::io::AsRawHandle;

#[cfg(windows)]
use windows_sys::Win32::Foundation::{CloseHandle, HANDLE, LocalFree};
#[cfg(windows)]
use windows_sys::Win32::Security::Authorization::{
    ConvertSidToStringSidW, ConvertStringSecurityDescriptorToSecurityDescriptorW, SDDL_REVISION_1,
};
#[cfg(windows)]
use windows_sys::Win32::Security::{
    CheckTokenMembership, CreateWellKnownSid, GetTokenInformation, PSECURITY_DESCRIPTOR, PSID,
    SECURITY_ATTRIBUTES, SID_AND_ATTRIBUTES, TOKEN_GROUPS, TOKEN_LINKED_TOKEN, TOKEN_QUERY,
    TOKEN_USER, TokenGroups, TokenLinkedToken, TokenUser, WinBuiltinAdministratorsSid,
    WinLocalSystemSid,
};
#[cfg(windows)]
use windows_sys::Win32::System::Pipes::GetNamedPipeClientProcessId;
#[cfg(windows)]
use windows_sys::Win32::System::Threading::{
    GetCurrentProcess, OpenProcess, OpenProcessToken, PROCESS_QUERY_LIMITED_INFORMATION,
};

#[cfg(windows)]
const SYSTEM_SID_STR: &str = "S-1-5-18";

#[cfg(windows)]
const ADMIN_SID_STR: &str = "S-1-5-32-544";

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

#[cfg(windows)]
fn sid_to_string(sid: PSID) -> io::Result<String> {
    if sid.is_null() {
        return Err(io::Error::new(io::ErrorKind::InvalidInput, "null SID"));
    }
    let mut sid_wide: *mut u16 = std::ptr::null_mut();
    let ok = unsafe { ConvertSidToStringSidW(sid, &mut sid_wide) };
    if ok == 0 || sid_wide.is_null() {
        return Err(io::Error::last_os_error());
    }
    let mut len = 0usize;
    unsafe {
        while *sid_wide.add(len) != 0 {
            len += 1;
        }
        let slice = std::slice::from_raw_parts(sid_wide, len);
        let s = String::from_utf16_lossy(slice);
        let _ = LocalFree(sid_wide.cast());
        Ok(s)
    }
}

#[cfg(windows)]
fn token_user_sid_string(token: HANDLE) -> io::Result<String> {
    let mut needed: u32 = 0;
    unsafe {
        GetTokenInformation(token, TokenUser, std::ptr::null_mut(), 0, &mut needed);
    }
    if needed == 0 {
        return Err(io::Error::last_os_error());
    }
    let mut buf = vec![0u8; needed as usize];
    let ok = unsafe {
        GetTokenInformation(
            token,
            TokenUser,
            buf.as_mut_ptr().cast(),
            needed,
            &mut needed,
        )
    };
    if ok == 0 {
        return Err(io::Error::last_os_error());
    }
    let user = unsafe { &*(buf.as_ptr().cast::<TOKEN_USER>()) };
    sid_to_string(user.User.Sid)
}

#[cfg(windows)]
fn current_process_sid_string() -> Option<String> {
    let mut token: HANDLE = std::ptr::null_mut();
    let ok = unsafe { OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &mut token) };
    if ok == 0 || token.is_null() {
        return None;
    }
    let sid = token_user_sid_string(token).ok();
    unsafe {
        CloseHandle(token);
    }
    sid
}

#[cfg(windows)]
fn token_has_well_known_sid(token: HANDLE, sid_type: i32) -> bool {
    let mut sid_buf = [0u8; 68];
    let mut sid_len = sid_buf.len() as u32;
    let ok = unsafe {
        CreateWellKnownSid(
            sid_type,
            std::ptr::null_mut(),
            sid_buf.as_mut_ptr().cast(),
            &mut sid_len,
        )
    };
    if ok == 0 {
        return false;
    }
    let mut is_member: i32 = 0;
    let check_ok =
        unsafe { CheckTokenMembership(token, sid_buf.as_mut_ptr() as PSID, &mut is_member) };
    check_ok != 0 && is_member != 0
}

#[cfg(windows)]
fn token_is_admin_or_linked_admin(token: HANDLE) -> bool {
    if token_has_well_known_sid(token, WinBuiltinAdministratorsSid) {
        return true;
    }
    // A UAC-filtered administrator token carries only the deny-only
    // Administrators SID, so inspect the linked token's group list instead of
    // trusting the elevation type alone. Querying the linked token from a
    // Session 0 LocalSystem service can yield an identification token, for
    // which CheckTokenMembership is unreliable; TokenGroups still lists the
    // built-in Administrators SID explicitly.
    let mut linked = TOKEN_LINKED_TOKEN {
        LinkedToken: std::ptr::null_mut(),
    };
    let mut needed: u32 = 0;
    let ok = unsafe {
        GetTokenInformation(
            token,
            TokenLinkedToken,
            std::ptr::addr_of_mut!(linked).cast(),
            std::mem::size_of::<TOKEN_LINKED_TOKEN>() as u32,
            &mut needed,
        )
    };
    if ok == 0 || linked.LinkedToken.is_null() {
        return false;
    }
    let is_admin = token_groups_contain_sid_string(linked.LinkedToken, ADMIN_SID_STR);
    unsafe {
        CloseHandle(linked.LinkedToken);
    }
    is_admin
}

#[cfg(windows)]
fn token_groups_contain_sid_string(token: HANDLE, target_sid: &str) -> bool {
    if token.is_null() {
        return false;
    }
    let mut needed: u32 = 0;
    unsafe {
        GetTokenInformation(token, TokenGroups, std::ptr::null_mut(), 0, &mut needed);
    }
    if needed == 0 {
        return false;
    }
    let words = (needed as usize).div_ceil(std::mem::size_of::<u64>());
    let mut buf = vec![0u64; words];
    let ok = unsafe {
        GetTokenInformation(
            token,
            TokenGroups,
            buf.as_mut_ptr().cast(),
            needed,
            &mut needed,
        )
    };
    if ok == 0 {
        return false;
    }
    let groups = unsafe { &*(buf.as_ptr().cast::<TOKEN_GROUPS>()) };
    let group_count = groups.GroupCount as usize;
    let first = std::ptr::addr_of!(groups.Groups) as *const SID_AND_ATTRIBUTES;
    for index in 0..group_count {
        let entry = unsafe { &*first.add(index) };
        if entry.Sid.is_null() {
            continue;
        }
        if let Ok(sid_text) = sid_to_string(entry.Sid) {
            if sid_text.eq_ignore_ascii_case(target_sid) {
                return true;
            }
        }
    }
    false
}

#[cfg(windows)]
fn configured_windows_allowed_sid() -> Option<String> {
    std::env::var("CUBBY_NETD_ALLOWED_SID")
        .ok()
        .map(|s| s.trim().to_owned())
        .filter(|s| {
            s.starts_with("S-1-")
                && s.bytes()
                    .all(|b| b.is_ascii_digit() || b == b'-' || b == b'S')
        })
}

#[cfg(windows)]
fn build_windows_pipe_sddl(server_sid: Option<&str>, allowed_sid: Option<&str>) -> String {
    let mut sddl = String::from("D:(A;;GA;;;SY)(A;;GA;;;BA)");
    let mut has_explicit_user = false;

    if let Some(sid) = allowed_sid.map(str::trim).filter(|s| !s.is_empty()) {
        sddl.push_str(&format!("(A;;GRGW;;;{sid})"));
        has_explicit_user = true;
    }

    if let Some(sid) = server_sid.map(str::trim).filter(|s| !s.is_empty()) {
        if sid != SYSTEM_SID_STR && Some(sid) != allowed_sid.map(str::trim) {
            sddl.push_str(&format!("(A;;GRGW;;;{sid})"));
            has_explicit_user = true;
        }
    }

    // 以 SYSTEM 服务运行且未显式指定 CUBBY_NETD_ALLOWED_SID 时：
    // Windows UAC 拆分令牌下，非提权的管理员桌面进程无法凭 BA 打开管道（会报 os error 5），
    // 因此允许 IU 打开句柄，再由 check_windows_pipe_client 做 TokenLinkedToken 强鉴权。
    if !has_explicit_user {
        sddl.push_str("(A;;GRGW;;;IU)");
    }

    sddl
}

#[cfg(windows)]
fn check_windows_pipe_client(
    pipe: &tokio::net::windows::named_pipe::NamedPipeServer,
    server_sid: Option<&str>,
    allowed_sid: Option<&str>,
) -> Result<(), ipc::IpcError> {
    let mut client_pid: u32 = 0;
    let handle = pipe.as_raw_handle() as HANDLE;
    let ok = unsafe { GetNamedPipeClientProcessId(handle, &mut client_pid) };
    if ok == 0 || client_pid == 0 {
        return Err(ipc::IpcError::new(
            ipc::ErrorCode::IpcUnauthorized,
            "failed to resolve Windows named pipe client PID",
        ));
    }
    let proc_handle = unsafe { OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, client_pid) };
    if proc_handle.is_null() {
        return Err(ipc::IpcError::new(
            ipc::ErrorCode::IpcUnauthorized,
            format!("unable to inspect pipe client process {client_pid}"),
        ));
    }
    let mut token: HANDLE = std::ptr::null_mut();
    let tok_ok = unsafe { OpenProcessToken(proc_handle, TOKEN_QUERY, &mut token) };
    unsafe {
        CloseHandle(proc_handle);
    }
    if tok_ok == 0 || token.is_null() {
        return Err(ipc::IpcError::new(
            ipc::ErrorCode::IpcUnauthorized,
            format!("unable to open token for pipe client process {client_pid}"),
        ));
    }
    let client_sid = token_user_sid_string(token).ok();
    let authorized = token_has_well_known_sid(token, WinLocalSystemSid)
        || token_is_admin_or_linked_admin(token)
        || match (&client_sid, allowed_sid, server_sid) {
            (Some(csid), Some(asid), _) if csid == asid => true,
            (Some(csid), _, Some(ssid)) if ssid != SYSTEM_SID_STR && csid == ssid => true,
            _ => false,
        };
    unsafe {
        CloseHandle(token);
    }
    if authorized {
        Ok(())
    } else {
        Err(ipc::IpcError::new(
            ipc::ErrorCode::IpcUnauthorized,
            format!(
                "unauthorized Windows pipe client pid={} sid={}",
                client_pid,
                client_sid.as_deref().unwrap_or("<unknown>")
            ),
        ))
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

    let server_sid = current_process_sid_string();
    let allowed_sid = configured_windows_allowed_sid();
    let sddl = build_windows_pipe_sddl(server_sid.as_deref(), allowed_sid.as_deref());
    let descriptor = LocalSecurityDescriptor::from_sddl(&sddl)?;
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
        let mut connected = server;
        let mut next_options = ServerOptions::new();
        next_options.reject_remote_clients(true);
        server = unsafe {
            next_options
                .create_with_security_attributes_raw(pipe_name.as_os_str(), attributes_ptr)?
        };
        if let Err(unauth) =
            check_windows_pipe_client(&connected, server_sid.as_deref(), allowed_sid.as_deref())
        {
            let resp = ipc::Response::error(Value::Null, unauth);
            let _ = write_response(&mut connected, &resp, true).await;
            continue;
        }
        let controller = Arc::clone(&controller);
        tokio::spawn(async move {
            let _ = handle_connection(connected, controller).await;
        });
    }
}

#[cfg(unix)]
fn configured_unix_allowed_uid() -> Option<u32> {
    std::env::var("CUBBY_NETD_ALLOWED_UID")
        .ok()
        .and_then(|v| v.trim().parse::<u32>().ok())
}

#[cfg(unix)]
fn configured_unix_allowed_gid() -> Option<u32> {
    std::env::var("CUBBY_NETD_ALLOWED_GID")
        .ok()
        .and_then(|v| v.trim().parse::<u32>().ok())
}

#[cfg(unix)]
fn check_unix_peer_cred(
    stream: &tokio::net::UnixStream,
    allowed_uid: Option<u32>,
    allowed_gid: Option<u32>,
) -> Result<(), ipc::IpcError> {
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
    if cred.uid() == 0
        || cred.uid() == server_uid
        || allowed_uid.is_some_and(|u| cred.uid() == u)
        || allowed_gid.is_some_and(|g| cred.gid() == g)
    {
        Ok(())
    } else {
        Err(ipc::IpcError::new(
            ipc::ErrorCode::IpcUnauthorized,
            format!("unauthorized caller uid={} gid={}", cred.uid(), cred.gid()),
        ))
    }
}

#[cfg(unix)]
async fn serve_unix(path: &Path, controller: Arc<dyn ipc::TunnelController>) -> io::Result<()> {
    use std::os::unix::fs::PermissionsExt;

    let allowed_uid = configured_unix_allowed_uid();
    let allowed_gid = configured_unix_allowed_gid();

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
    if allowed_uid.is_some() || allowed_gid.is_some() {
        let _ = std::os::unix::fs::chown(path, allowed_uid, allowed_gid);
        std::fs::set_permissions(path, std::fs::Permissions::from_mode(0o660))?;
    } else {
        std::fs::set_permissions(path, std::fs::Permissions::from_mode(0o600))?;
    }
    loop {
        let (mut stream, _) = listener.accept().await?;
        if let Err(unauth) = check_unix_peer_cred(&stream, allowed_uid, allowed_gid) {
            let resp = ipc::Response::error(Value::Null, unauth);
            let _ = write_response(&mut stream, &resp, true).await;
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

    #[cfg(windows)]
    #[test]
    fn windows_null_token_has_no_admin_group() {
        let null_token: HANDLE = std::ptr::null_mut();
        assert!(!token_groups_contain_sid_string(null_token, ADMIN_SID_STR));
        assert!(sid_to_string(std::ptr::null_mut()).is_err());
    }

    #[cfg(windows)]
    #[test]
    fn windows_current_process_admin_token_is_recognized() {
        let mut token: HANDLE = std::ptr::null_mut();
        let ok = unsafe { OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &mut token) };
        assert_ne!(ok, 0);
        let sid = token_user_sid_string(token).ok();
        let direct_admin = token_has_well_known_sid(token, WinBuiltinAdministratorsSid);
        let mut linked = TOKEN_LINKED_TOKEN {
            LinkedToken: std::ptr::null_mut(),
        };
        let mut needed: u32 = 0;
        let linked_ok = unsafe {
            GetTokenInformation(
                token,
                TokenLinkedToken,
                std::ptr::addr_of_mut!(linked).cast(),
                std::mem::size_of::<TOKEN_LINKED_TOKEN>() as u32,
                &mut needed,
            )
        };
        let mut linked_admin = false;
        if linked_ok != 0 && !linked.LinkedToken.is_null() {
            linked_admin = token_groups_contain_sid_string(linked.LinkedToken, ADMIN_SID_STR);
            unsafe {
                CloseHandle(linked.LinkedToken);
            }
        }
        let recognized = token_is_admin_or_linked_admin(token);
        unsafe {
            CloseHandle(token);
        }
        assert_eq!(
            recognized,
            direct_admin || linked_admin,
            "token admin mismatch: sid={sid:?} direct={direct_admin} linked={linked_admin}"
        );
    }

    #[cfg(windows)]
    #[test]
    fn windows_pipe_sddl_grants_interactive_users_only_without_explicit_user() {
        let system_fallback = build_windows_pipe_sddl(Some("S-1-5-18"), None);
        assert_eq!(system_fallback, "D:(A;;GA;;;SY)(A;;GA;;;BA)(A;;GRGW;;;IU)");

        let explicit_allowed =
            build_windows_pipe_sddl(Some("S-1-5-18"), Some("S-1-5-21-1-2-3-1001"));
        assert!(!explicit_allowed.contains("(A;;GRGW;;;IU)"));
        assert!(explicit_allowed.contains("(A;;GRGW;;;S-1-5-21-1-2-3-1001)"));

        let non_system = build_windows_pipe_sddl(Some("S-1-5-21-1-2-3-1001"), None);
        assert!(!non_system.contains("(A;;GRGW;;;IU)"));
        assert!(non_system.contains("(A;;GRGW;;;S-1-5-21-1-2-3-1001)"));

        let explicit_system = build_windows_pipe_sddl(Some("S-1-5-18"), Some("S-1-5-18"));
        assert!(!explicit_system.contains("(A;;GRGW;;;IU)"));
        assert!(explicit_system.contains("(A;;GRGW;;;S-1-5-18)"));
    }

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
