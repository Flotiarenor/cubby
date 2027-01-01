pub mod config;
pub mod engine;
pub mod ipc;
pub mod peer_table;

pub const VERSION: &str = env!("CARGO_PKG_VERSION");
pub const PROTOCOL_MAJOR: u32 = 1;

pub fn version_line() -> String {
    format!("cubby-netd {VERSION} (protocol {PROTOCOL_MAJOR})")
}

pub fn platform_key() -> &'static str {
    if cfg!(all(target_os = "windows", target_arch = "x86_64")) {
        "windows-x86_64"
    } else if cfg!(all(target_os = "linux", target_arch = "x86_64")) {
        "linux-x86_64"
    } else {
        "unsupported"
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn platform_key_matches_target() {
        let expected = if cfg!(all(target_os = "windows", target_arch = "x86_64")) {
            "windows-x86_64"
        } else if cfg!(all(target_os = "linux", target_arch = "x86_64")) {
            "linux-x86_64"
        } else {
            "unsupported"
        };
        assert_eq!(platform_key(), expected);
    }
}
