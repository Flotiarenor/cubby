use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};

pub const SERVICE_NAME: &str = "CubbyNetd";
pub const SERVICE_DISPLAY_NAME: &str = "Cubby Virtual Network Service";
pub const DEFAULT_INSTALL_DIR: &str = r"C:\Program Files\Cubby\net";

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ServiceStatusReport {
    pub installed: bool,
    pub running: bool,
    pub state: String,
    pub install_dir: String,
}

pub fn default_install_dir() -> PathBuf {
    PathBuf::from(DEFAULT_INSTALL_DIR)
}

#[cfg(windows)]
use std::ffi::c_void;
#[cfg(windows)]
use std::sync::Mutex;
#[cfg(windows)]
use std::sync::OnceLock;
#[cfg(windows)]
use std::sync::atomic::{AtomicBool, AtomicPtr, Ordering};
#[cfg(windows)]
use std::time::{Duration, Instant};

#[cfg(windows)]
use cubby_net_core::ipc::TunnelController;
#[cfg(windows)]
use windows_sys::Win32::Foundation::{
    ERROR_SERVICE_ALREADY_RUNNING, ERROR_SERVICE_DOES_NOT_EXIST, ERROR_SERVICE_MARKED_FOR_DELETE,
    ERROR_SERVICE_NOT_ACTIVE,
};
#[cfg(windows)]
use windows_sys::Win32::Storage::FileSystem::{DELETE, MOVEFILE_DELAY_UNTIL_REBOOT, MoveFileExW};
#[cfg(windows)]
use windows_sys::Win32::System::Services::{
    ChangeServiceConfigW, CloseServiceHandle, ControlService, CreateServiceW, DeleteService,
    OpenSCManagerW, OpenServiceW, QueryServiceStatus, RegisterServiceCtrlHandlerExW, SC_HANDLE,
    SC_MANAGER_ALL_ACCESS, SC_MANAGER_CONNECT, SERVICE_ACCEPT_SHUTDOWN, SERVICE_ACCEPT_STOP,
    SERVICE_ALL_ACCESS, SERVICE_AUTO_START, SERVICE_CONTROL_SHUTDOWN, SERVICE_CONTROL_STOP,
    SERVICE_ERROR_NORMAL, SERVICE_PAUSED, SERVICE_QUERY_STATUS, SERVICE_RUNNING,
    SERVICE_START_PENDING, SERVICE_STATUS, SERVICE_STATUS_HANDLE, SERVICE_STOP,
    SERVICE_STOP_PENDING, SERVICE_STOPPED, SERVICE_TABLE_ENTRYW, SERVICE_WIN32_OWN_PROCESS,
    SetServiceStatus, StartServiceCtrlDispatcherW, StartServiceW,
};

#[cfg(windows)]
use crate::controller::DaemonController;
#[cfg(windows)]
use crate::ipc_server;

#[cfg(windows)]
const STOP_TIMEOUT: Duration = Duration::from_secs(5);

#[cfg(windows)]
static SERVICE_IPC_PATH: OnceLock<PathBuf> = OnceLock::new();

#[cfg(windows)]
static SERVICE_SHUTDOWN_TX: Mutex<Option<tokio::sync::watch::Sender<bool>>> = Mutex::new(None);

#[cfg(windows)]
static SERVICE_STOP_REQUESTED: AtomicBool = AtomicBool::new(false);

#[cfg(windows)]
static SERVICE_STATUS_HANDLE_PTR: AtomicPtr<c_void> = AtomicPtr::new(std::ptr::null_mut());

#[cfg(windows)]
struct ScHandle(SC_HANDLE);

#[cfg(windows)]
impl Drop for ScHandle {
    fn drop(&mut self) {
        if !self.0.is_null() {
            let _ = unsafe { CloseServiceHandle(self.0) };
        }
    }
}

#[cfg(windows)]
fn to_wide(text: &str) -> Vec<u16> {
    text.encode_utf16().chain(std::iter::once(0)).collect()
}

#[cfg(windows)]
fn last_error_code() -> u32 {
    std::io::Error::last_os_error()
        .raw_os_error()
        .and_then(|code| u32::try_from(code).ok())
        .unwrap_or_default()
}

#[cfg(windows)]
fn error_with_code(context: &str, code: u32) -> String {
    let message = match i32::try_from(code) {
        Ok(code) => std::io::Error::from_raw_os_error(code).to_string(),
        Err(_) => format!("error {code}"),
    };
    format!("{context}: {message} (error {code})")
}

#[cfg(windows)]
fn paths_refer_to_same_file(first: &Path, second: &Path) -> bool {
    match (std::fs::canonicalize(first), std::fs::canonicalize(second)) {
        (Ok(first), Ok(second)) => first == second,
        _ => first == second,
    }
}

#[cfg(windows)]
fn remove_file_or_schedule_reboot(path: &Path) -> Result<(), String> {
    match std::fs::remove_file(path) {
        Ok(()) => Ok(()),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(error) => {
            let wide = to_wide(&path.to_string_lossy());
            let scheduled = unsafe {
                MoveFileExW(wide.as_ptr(), std::ptr::null(), MOVEFILE_DELAY_UNTIL_REBOOT)
            };
            if scheduled != 0 {
                Ok(())
            } else {
                let code = last_error_code();
                Err(format!(
                    "failed to remove {}: {error} (MoveFileExW error {code})",
                    path.display()
                ))
            }
        }
    }
}

#[cfg(windows)]
fn open_sc_manager(access: u32) -> Result<ScHandle, String> {
    let raw = unsafe { OpenSCManagerW(std::ptr::null(), std::ptr::null(), access) };
    if raw.is_null() {
        return Err(error_with_code("OpenSCManagerW failed", last_error_code()));
    }
    Ok(ScHandle(raw))
}

#[cfg(windows)]
fn open_service(manager: &ScHandle, access: u32) -> Result<Option<ScHandle>, String> {
    let name = to_wide(SERVICE_NAME);
    let raw = unsafe { OpenServiceW(manager.0, name.as_ptr(), access) };
    if raw.is_null() {
        let code = last_error_code();
        if code == ERROR_SERVICE_DOES_NOT_EXIST {
            return Ok(None);
        }
        let context = format!("OpenServiceW({SERVICE_NAME}) failed");
        return Err(error_with_code(&context, code));
    }
    Ok(Some(ScHandle(raw)))
}

#[cfg(windows)]
fn stop_service_and_wait(service: SC_HANDLE) -> Result<(), String> {
    let start = Instant::now();
    let mut stop_requested = false;
    loop {
        let mut status = SERVICE_STATUS::default();
        let queried = unsafe { QueryServiceStatus(service, &mut status) };
        if queried == 0 {
            return Err(error_with_code(
                "QueryServiceStatus failed",
                last_error_code(),
            ));
        }
        if status.dwCurrentState == SERVICE_STOPPED {
            return Ok(());
        }
        let should_stop =
            status.dwCurrentState == SERVICE_RUNNING || status.dwCurrentState == SERVICE_PAUSED;
        if !stop_requested && should_stop {
            let mut control_status = SERVICE_STATUS::default();
            let controlled =
                unsafe { ControlService(service, SERVICE_CONTROL_STOP, &mut control_status) };
            if controlled == 0 {
                let code = last_error_code();
                if code != ERROR_SERVICE_NOT_ACTIVE {
                    return Err(error_with_code(
                        "ControlService(SERVICE_CONTROL_STOP) failed",
                        code,
                    ));
                }
            }
            stop_requested = true;
        }
        if start.elapsed() >= STOP_TIMEOUT {
            return Err(format!(
                "timed out waiting for service {SERVICE_NAME} to stop"
            ));
        }
        std::thread::sleep(Duration::from_millis(100));
    }
}

#[cfg(windows)]
fn stop_existing_service() -> Result<(), String> {
    let manager = open_sc_manager(SC_MANAGER_ALL_ACCESS)?;
    let Some(service) = open_service(&manager, SERVICE_STOP | SERVICE_QUERY_STATUS)? else {
        return Ok(());
    };
    stop_service_and_wait(service.0)
}

#[cfg(windows)]
fn register_and_start_service(install_dir: &Path) -> Result<(), String> {
    let manager = open_sc_manager(SC_MANAGER_ALL_ACCESS)?;
    let service_name = to_wide(SERVICE_NAME);
    let display_name = to_wide(SERVICE_DISPLAY_NAME);
    let executable = install_dir.join("cubby-netd.exe");
    let binary_path = format!("\"{}\" --service", executable.display());
    let binary_path_wide = to_wide(&binary_path);

    let existing = unsafe { OpenServiceW(manager.0, service_name.as_ptr(), SERVICE_ALL_ACCESS) };
    let service = if existing.is_null() {
        let code = last_error_code();
        if code != ERROR_SERVICE_DOES_NOT_EXIST {
            let context = format!("OpenServiceW({SERVICE_NAME}) failed");
            return Err(error_with_code(&context, code));
        }
        let created = unsafe {
            CreateServiceW(
                manager.0,
                service_name.as_ptr(),
                display_name.as_ptr(),
                SERVICE_ALL_ACCESS,
                SERVICE_WIN32_OWN_PROCESS,
                SERVICE_AUTO_START,
                SERVICE_ERROR_NORMAL,
                binary_path_wide.as_ptr(),
                std::ptr::null(),
                std::ptr::null_mut(),
                std::ptr::null(),
                std::ptr::null(),
                std::ptr::null(),
            )
        };
        if created.is_null() {
            return Err(error_with_code("CreateServiceW failed", last_error_code()));
        }
        ScHandle(created)
    } else {
        let service = ScHandle(existing);
        let changed = unsafe {
            ChangeServiceConfigW(
                service.0,
                SERVICE_WIN32_OWN_PROCESS,
                SERVICE_AUTO_START,
                SERVICE_ERROR_NORMAL,
                binary_path_wide.as_ptr(),
                std::ptr::null(),
                std::ptr::null_mut(),
                std::ptr::null(),
                std::ptr::null(),
                std::ptr::null(),
                std::ptr::null(),
            )
        };
        if changed == 0 {
            return Err(error_with_code(
                "ChangeServiceConfigW failed",
                last_error_code(),
            ));
        }
        service
    };

    let started = unsafe { StartServiceW(service.0, 0, std::ptr::null()) };
    if started == 0 {
        let code = last_error_code();
        if code != ERROR_SERVICE_ALREADY_RUNNING {
            return Err(error_with_code("StartServiceW failed", code));
        }
    }
    Ok(())
}

#[cfg(not(windows))]
pub fn install_service(_install_dir: &Path, _wintun_src: Option<&Path>) -> Result<(), String> {
    Err("Windows service support is only available on Windows".to_owned())
}

#[cfg(windows)]
pub fn install_service(install_dir: &Path, wintun_src: Option<&Path>) -> Result<(), String> {
    std::fs::create_dir_all(install_dir).map_err(|error| {
        format!(
            "failed to create install directory {}: {error}",
            install_dir.display()
        )
    })?;

    stop_existing_service()?;

    let source_exe = std::env::current_exe()
        .map_err(|error| format!("failed to resolve current executable: {error}"))?;
    let target_exe = install_dir.join("cubby-netd.exe");
    if !paths_refer_to_same_file(&source_exe, &target_exe) {
        std::fs::copy(&source_exe, &target_exe).map_err(|error| {
            format!(
                "failed to copy {} to {}: {error}",
                source_exe.display(),
                target_exe.display()
            )
        })?;
    }

    let target_wintun = install_dir.join("wintun.dll");
    let source_wintun = match wintun_src {
        Some(path) => Some(path.to_path_buf()),
        None => source_exe
            .parent()
            .map(|directory| directory.join("wintun.dll"))
            .filter(|path| path.is_file()),
    };
    if let Some(source_wintun) = source_wintun {
        if !paths_refer_to_same_file(&source_wintun, &target_wintun) {
            std::fs::copy(&source_wintun, &target_wintun).map_err(|error| {
                format!(
                    "failed to copy {} to {}: {error}",
                    source_wintun.display(),
                    target_wintun.display()
                )
            })?;
        }
    }

    crate::acl_win::verify_protected_path(&target_exe).map_err(|error| {
        format!(
            "protected path verification failed for {}: {error}",
            target_exe.display()
        )
    })?;
    if target_wintun.exists() {
        crate::acl_win::verify_protected_path(&target_wintun).map_err(|error| {
            format!(
                "protected path verification failed for {}: {error}",
                target_wintun.display()
            )
        })?;
    }

    register_and_start_service(install_dir)
}

#[cfg(not(windows))]
pub fn uninstall_service(_install_dir: &Path) -> Result<(), String> {
    Err("Windows service support is only available on Windows".to_owned())
}

#[cfg(windows)]
pub fn uninstall_service(install_dir: &Path) -> Result<(), String> {
    let manager = open_sc_manager(SC_MANAGER_CONNECT)?;
    if let Some(service) = open_service(&manager, DELETE | SERVICE_STOP | SERVICE_QUERY_STATUS)? {
        stop_service_and_wait(service.0)?;
        let deleted = unsafe { DeleteService(service.0) };
        if deleted == 0 {
            let code = last_error_code();
            if code != ERROR_SERVICE_MARKED_FOR_DELETE {
                return Err(error_with_code("DeleteService failed", code));
            }
        }
    }

    remove_file_or_schedule_reboot(&install_dir.join("cubby-netd.exe"))?;
    remove_file_or_schedule_reboot(&install_dir.join("wintun.dll"))?;
    Ok(())
}

#[cfg(not(windows))]
pub fn query_service_status(install_dir: &Path) -> ServiceStatusReport {
    ServiceStatusReport {
        installed: false,
        running: false,
        state: "not_installed".to_owned(),
        install_dir: install_dir.to_string_lossy().into_owned(),
    }
}

#[cfg(windows)]
pub fn query_service_status(install_dir: &Path) -> ServiceStatusReport {
    let install_dir = install_dir.to_string_lossy().into_owned();
    let handle_failure = |installed: bool, running: bool, state: &str| ServiceStatusReport {
        installed,
        running,
        state: state.to_owned(),
        install_dir: install_dir.clone(),
    };

    let Ok(manager) = open_sc_manager(SC_MANAGER_CONNECT) else {
        return handle_failure(false, false, "not_installed");
    };
    let Ok(service) = open_service(&manager, SERVICE_QUERY_STATUS) else {
        return handle_failure(false, false, "not_installed");
    };
    let Some(service) = service else {
        return handle_failure(false, false, "not_installed");
    };
    let mut status = SERVICE_STATUS::default();
    let queried = unsafe { QueryServiceStatus(service.0, &mut status) };
    if queried == 0 {
        return handle_failure(true, false, "stopped");
    }
    let running = status.dwCurrentState == SERVICE_RUNNING;
    handle_failure(true, running, if running { "running" } else { "stopped" })
}

#[cfg(not(windows))]
pub fn run_as_service(_ipc_path: PathBuf) -> Result<(), String> {
    Err("Windows service support is only available on Windows".to_owned())
}

#[cfg(windows)]
fn set_service_status(
    handle: SERVICE_STATUS_HANDLE,
    state: u32,
    controls_accepted: u32,
    exit_code: u32,
    checkpoint: u32,
    wait_hint: u32,
) {
    if handle.is_null() {
        return;
    }
    let status = SERVICE_STATUS {
        dwServiceType: SERVICE_WIN32_OWN_PROCESS,
        dwCurrentState: state,
        dwControlsAccepted: controls_accepted,
        dwWin32ExitCode: exit_code,
        dwServiceSpecificExitCode: 0,
        dwCheckPoint: checkpoint,
        dwWaitHint: wait_hint,
    };
    let _ = unsafe { SetServiceStatus(handle, &status) };
}

#[cfg(windows)]
async fn wait_for_shutdown(receiver: &mut tokio::sync::watch::Receiver<bool>) {
    loop {
        if *receiver.borrow() {
            return;
        }
        if receiver.changed().await.is_err() {
            return;
        }
    }
}

#[cfg(windows)]
fn run_service_body() -> Result<(), String> {
    let ipc_path = SERVICE_IPC_PATH
        .get()
        .cloned()
        .ok_or_else(|| "service IPC path is not initialized".to_owned())?;
    let (shutdown_tx, mut shutdown_rx) = tokio::sync::watch::channel(false);
    {
        let mut slot = SERVICE_SHUTDOWN_TX
            .lock()
            .map_err(|_| "service shutdown state lock poisoned".to_owned())?;
        *slot = Some(shutdown_tx);
    }
    if SERVICE_STOP_REQUESTED.load(Ordering::SeqCst) {
        if let Ok(slot) = SERVICE_SHUTDOWN_TX.lock() {
            if let Some(tx) = slot.as_ref() {
                let _ = tx.send(true);
            }
        }
    }

    let runtime = tokio::runtime::Builder::new_multi_thread()
        .enable_all()
        .build()
        .map_err(|error| format!("failed to start tokio runtime: {error}"))?;
    let handle = SERVICE_STATUS_HANDLE_PTR.load(Ordering::SeqCst);
    set_service_status(
        handle,
        SERVICE_RUNNING,
        SERVICE_ACCEPT_STOP | SERVICE_ACCEPT_SHUTDOWN,
        0,
        0,
        0,
    );

    let result = runtime.block_on(async move {
        let controller = std::sync::Arc::new(DaemonController::new(false));
        let controller_trait: std::sync::Arc<dyn TunnelController> = controller.clone();
        let serve_result = tokio::select! {
            result = ipc_server::serve(&ipc_path, controller_trait) => result,
            _ = wait_for_shutdown(&mut shutdown_rx) => Ok(()),
        };
        if let Err(error) = &serve_result {
            eprintln!("cubby-netd service IPC server error: {error}");
        }
        let _ = controller.stop_tunnel().await;
        serve_result.map_err(|error| format!("IPC server error: {error}"))
    });
    if let Ok(mut slot) = SERVICE_SHUTDOWN_TX.lock() {
        *slot = None;
    }
    result
}

#[cfg(windows)]
unsafe extern "system" fn service_ctrl_handler(
    control: u32,
    _event_type: u32,
    _event_data: *mut c_void,
    _context: *mut c_void,
) -> u32 {
    if control == SERVICE_CONTROL_STOP || control == SERVICE_CONTROL_SHUTDOWN {
        SERVICE_STOP_REQUESTED.store(true, Ordering::SeqCst);
        let handle = SERVICE_STATUS_HANDLE_PTR.load(Ordering::SeqCst);
        set_service_status(handle, SERVICE_STOP_PENDING, 0, 0, 1, 5_000);
        if let Ok(slot) = SERVICE_SHUTDOWN_TX.lock() {
            if let Some(tx) = slot.as_ref() {
                let _ = tx.send(true);
            }
        }
    }
    0
}

#[cfg(windows)]
unsafe extern "system" fn service_main(_num_args: u32, _arg_vectors: *mut *mut u16) {
    let service_name = to_wide(SERVICE_NAME);
    let handle = unsafe {
        RegisterServiceCtrlHandlerExW(
            service_name.as_ptr(),
            Some(service_ctrl_handler),
            std::ptr::null(),
        )
    };
    if handle.is_null() {
        return;
    }
    SERVICE_STATUS_HANDLE_PTR.store(handle, Ordering::SeqCst);
    set_service_status(handle, SERVICE_START_PENDING, 0, 0, 1, 5_000);

    let result = run_service_body();
    if let Err(error) = result {
        eprintln!("cubby-netd service failed: {error}");
    }

    set_service_status(handle, SERVICE_STOPPED, 0, 0, 0, 0);
    SERVICE_STATUS_HANDLE_PTR.store(std::ptr::null_mut(), Ordering::SeqCst);
}

#[cfg(windows)]
pub fn run_as_service(ipc_path: PathBuf) -> Result<(), String> {
    let current_executable = std::env::current_exe()
        .map_err(|error| format!("failed to resolve current executable: {error}"))?;
    crate::acl_win::verify_protected_path(&current_executable)
        .map_err(|error| format!("refusing to run as service: {error}"))?;
    SERVICE_IPC_PATH
        .set(ipc_path)
        .map_err(|_| "service IPC path is already initialized".to_owned())?;
    SERVICE_STOP_REQUESTED.store(false, Ordering::SeqCst);
    if let Ok(mut slot) = SERVICE_SHUTDOWN_TX.lock() {
        *slot = None;
    }
    SERVICE_STATUS_HANDLE_PTR.store(std::ptr::null_mut(), Ordering::SeqCst);

    let mut service_name = to_wide(SERVICE_NAME);
    let table = [
        SERVICE_TABLE_ENTRYW {
            lpServiceName: service_name.as_mut_ptr(),
            lpServiceProc: Some(service_main),
        },
        SERVICE_TABLE_ENTRYW {
            lpServiceName: std::ptr::null_mut(),
            lpServiceProc: None,
        },
    ];
    let started = unsafe { StartServiceCtrlDispatcherW(table.as_ptr()) };
    if started == 0 {
        return Err(error_with_code(
            "StartServiceCtrlDispatcherW failed",
            last_error_code(),
        ));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn service_constants_and_defaults_are_stable() {
        assert_eq!(SERVICE_NAME, "CubbyNetd");
        assert_eq!(SERVICE_DISPLAY_NAME, "Cubby Virtual Network Service");
        assert_eq!(DEFAULT_INSTALL_DIR, r"C:\Program Files\Cubby\net");
        assert_eq!(default_install_dir(), PathBuf::from(DEFAULT_INSTALL_DIR));
    }

    #[test]
    fn status_report_serializes_expected_fields() {
        let report = ServiceStatusReport {
            installed: true,
            running: true,
            state: "running".to_owned(),
            install_dir: r"C:\Program Files\Cubby\net".to_owned(),
        };
        let value = serde_json::to_value(&report).expect("serialize report");
        assert_eq!(value["installed"], serde_json::json!(true));
        assert_eq!(value["running"], serde_json::json!(true));
        assert_eq!(value["state"], serde_json::json!("running"));
        assert_eq!(
            value["install_dir"],
            serde_json::json!(r"C:\Program Files\Cubby\net")
        );
    }

    #[cfg(not(windows))]
    #[test]
    fn non_windows_operations_report_unsupported() {
        let missing = Path::new("does-not-exist");
        assert!(install_service(missing, None).is_err());
        assert!(uninstall_service(missing).is_err());
        assert!(run_as_service(PathBuf::from("/tmp/cubby-netd.sock")).is_err());
        let report = query_service_status(missing);
        assert!(!report.installed);
        assert!(!report.running);
        assert_eq!(report.state, "not_installed");
        assert_eq!(report.install_dir, "does-not-exist");
    }
}
