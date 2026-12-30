use std::path::Path;

#[cfg(windows)]
use std::ffi::c_void;
#[cfg(windows)]
use std::os::windows::ffi::OsStrExt;
#[cfg(windows)]
use std::path::PathBuf;

#[cfg(windows)]
use windows_sys::Win32::Foundation::{ERROR_SUCCESS, GENERIC_ALL, GENERIC_WRITE, LocalFree};
#[cfg(windows)]
use windows_sys::Win32::Security::Authorization::{
    ConvertStringSidToSidW, GetNamedSecurityInfoW, SE_FILE_OBJECT,
};
#[cfg(windows)]
use windows_sys::Win32::Security::{
    ACCESS_ALLOWED_ACE, ACL, ACL_SIZE_INFORMATION, AclSizeInformation, DACL_SECURITY_INFORMATION,
    EqualSid, GetAce, GetAclInformation, INHERIT_ONLY_ACE, OWNER_SECURITY_INFORMATION,
    PSECURITY_DESCRIPTOR, PSID,
};
#[cfg(windows)]
use windows_sys::Win32::Storage::FileSystem::{
    DELETE, FILE_APPEND_DATA, FILE_DELETE_CHILD, FILE_WRITE_ATTRIBUTES, FILE_WRITE_DATA,
    FILE_WRITE_EA, WRITE_DAC, WRITE_OWNER,
};
#[cfg(windows)]
use windows_sys::Win32::System::SystemServices::ACCESS_ALLOWED_ACE_TYPE;

#[cfg(windows)]
const TRUSTED_SIDS: [&str; 3] = [
    "S-1-5-18",
    "S-1-5-32-544",
    "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464",
];

#[cfg(windows)]
const WRITE_ACCESS_MASK: u32 = FILE_WRITE_DATA
    | FILE_APPEND_DATA
    | FILE_WRITE_EA
    | FILE_WRITE_ATTRIBUTES
    | DELETE
    | FILE_DELETE_CHILD
    | WRITE_DAC
    | WRITE_OWNER
    | GENERIC_WRITE
    | GENERIC_ALL;

#[cfg(windows)]
const ROOT_WRITE_ACCESS_MASK: u32 = WRITE_ACCESS_MASK & !(FILE_APPEND_DATA | FILE_DELETE_CHILD);

#[cfg(windows)]
struct LocalFreeGuard(*mut c_void);

#[cfg(windows)]
impl Drop for LocalFreeGuard {
    fn drop(&mut self) {
        if !self.0.is_null() {
            let _ = unsafe { LocalFree(self.0) };
        }
    }
}

#[cfg(windows)]
fn to_wide(text: &str) -> Vec<u16> {
    text.encode_utf16().chain(std::iter::once(0)).collect()
}

#[cfg(windows)]
fn path_to_wide(path: &Path) -> Vec<u16> {
    path.as_os_str()
        .encode_wide()
        .chain(std::iter::once(0))
        .collect()
}

#[cfg(windows)]
fn strip_verbatim_prefix(path: &Path) -> PathBuf {
    let text = path.as_os_str().to_string_lossy();
    if let Some(rest) = text.strip_prefix("\\\\?\\UNC\\") {
        PathBuf::from(format!("\\\\{rest}"))
    } else if let Some(rest) = text.strip_prefix("\\\\?\\") {
        PathBuf::from(rest)
    } else {
        path.to_path_buf()
    }
}

#[cfg(windows)]
fn is_trusted_sid(sid: PSID) -> bool {
    if sid.is_null() {
        return false;
    }
    TRUSTED_SIDS
        .iter()
        .any(|trusted| sid_matches_text(sid, trusted))
}

#[cfg(windows)]
fn sid_matches_text(sid: PSID, text: &str) -> bool {
    let wide = to_wide(text);
    let mut reference: PSID = std::ptr::null_mut();
    let ok = unsafe { ConvertStringSidToSidW(wide.as_ptr(), &mut reference) };
    if ok == 0 || reference.is_null() {
        return false;
    }
    let equal = unsafe { EqualSid(sid, reference) } != 0;
    let _ = unsafe { LocalFree(reference) };
    equal
}

#[cfg(windows)]
fn check_path_acl(path: &Path) -> Result<(), String> {
    let display = path.display();
    let wide_path = path_to_wide(path);
    let mut owner: PSID = std::ptr::null_mut();
    let mut dacl: *mut ACL = std::ptr::null_mut();
    let mut security_descriptor: PSECURITY_DESCRIPTOR = std::ptr::null_mut();
    let result = unsafe {
        GetNamedSecurityInfoW(
            wide_path.as_ptr(),
            SE_FILE_OBJECT,
            DACL_SECURITY_INFORMATION | OWNER_SECURITY_INFORMATION,
            &mut owner,
            std::ptr::null_mut(),
            &mut dacl,
            std::ptr::null_mut(),
            &mut security_descriptor,
        )
    };
    if result != ERROR_SUCCESS {
        return Err(format!(
            "failed to read security information for {display}: error {result}"
        ));
    }
    let _guard = LocalFreeGuard(security_descriptor);
    if dacl.is_null() {
        return Err(format!("protected path {display} has no DACL"));
    }
    let mut info = ACL_SIZE_INFORMATION::default();
    let ok = unsafe {
        GetAclInformation(
            dacl,
            std::ptr::addr_of_mut!(info).cast::<c_void>(),
            std::mem::size_of::<ACL_SIZE_INFORMATION>() as u32,
            AclSizeInformation,
        )
    };
    if ok == 0 {
        return Err(format!("failed to query ACL for {display}"));
    }
    for index in 0..info.AceCount {
        let mut ace_ptr: *mut c_void = std::ptr::null_mut();
        let ok = unsafe { GetAce(dacl, index, &mut ace_ptr) };
        if ok == 0 || ace_ptr.is_null() {
            return Err(format!("failed to read ACE {index} for {display}"));
        }
        let ace = unsafe { &*ace_ptr.cast::<ACCESS_ALLOWED_ACE>() };
        if u32::from(ace.Header.AceType) != ACCESS_ALLOWED_ACE_TYPE {
            continue;
        }
        // Inherit-only ACEs apply to descendants rather than this object.
        if (u32::from(ace.Header.AceFlags) & INHERIT_ONLY_ACE) != 0 {
            continue;
        }
        // Standard Windows drive roots grant Authenticated Users FILE_APPEND_DATA
        // (create sibling folders), which cannot modify or replace existing
        // protected subdirectories such as Program Files or Windows.
        let mask = if path.parent().is_none() {
            ROOT_WRITE_ACCESS_MASK
        } else {
            WRITE_ACCESS_MASK
        };
        if (ace.Mask & mask) == 0 {
            continue;
        }
        let sid = std::ptr::addr_of!(ace.SidStart).cast_mut().cast::<c_void>();
        if !is_trusted_sid(sid) {
            return Err(format!(
                "protected path {display} has an untrusted write ACE"
            ));
        }
    }
    if !is_trusted_sid(owner) {
        return Err(format!("protected path {display} has an untrusted owner"));
    }
    Ok(())
}

#[cfg(not(windows))]
pub fn verify_protected_path(_path: &Path) -> Result<(), String> {
    Ok(())
}

#[cfg(windows)]
pub fn verify_protected_path(path: &Path) -> Result<(), String> {
    let display = path.display();
    let metadata = std::fs::metadata(path)
        .map_err(|error| format!("protected path {display} is not accessible: {error}"))?;
    if metadata.is_file() && metadata.len() == 0 {
        return Err(format!("protected file {display} is empty"));
    }
    let canonical = std::fs::canonicalize(path)
        .map_err(|error| format!("failed to canonicalize protected path {display}: {error}"))?;
    let canonical = strip_verbatim_prefix(&canonical);
    for ancestor in canonical.ancestors() {
        check_path_acl(ancestor)?;
    }
    Ok(())
}

#[cfg(all(test, not(windows)))]
mod tests {
    use super::*;

    #[test]
    fn non_windows_accepts_any_path() {
        assert!(verify_protected_path(Path::new("does-not-exist")).is_ok());
    }
}

#[cfg(all(test, windows))]
mod tests {
    use super::*;

    #[test]
    fn windows_checks_existence_and_untrusted_ace() {
        let pid = std::process::id();
        let missing = std::env::temp_dir().join(format!("cubby-netd-acl-missing-{pid}.tmp"));
        let _ = std::fs::remove_file(&missing);
        assert!(verify_protected_path(&missing).is_err());

        let file = std::env::temp_dir().join(format!("cubby-netd-acl-test-{pid}.tmp"));
        std::fs::write(&file, b"").expect("write empty temp file");
        assert!(verify_protected_path(&file).is_err());
        std::fs::write(&file, b"x").expect("write temp file");
        match verify_protected_path(&file) {
            Ok(()) => panic!("temporary file must be rejected"),
            Err(error) => assert!(
                error.contains("untrusted write ACE"),
                "expected untrusted write ACE error, got: {error}"
            ),
        }
        let _ = std::fs::remove_file(&file);

        let system_file = Path::new(r"C:\Windows\System32\kernel32.dll");
        if system_file.exists() {
            assert!(verify_protected_path(system_file).is_ok());
        }
    }
}
