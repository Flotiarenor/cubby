//! Windows 版本资源（资源管理器"属性 → 详细信息"里的文件说明、文件版本、产品名称、
//! 产品版本与语言）。
//!
//! 版本号由 tools/build_native.py 通过 CUBBY_APP_VERSION 传入（pyproject.toml 的
//! [project].version，唯一来源）；直接 cargo build 时退回本 crate 的 package.version。
//! 非 Windows 目标不编译资源，构建脚本直接返回。

fn numeric_version(version: &str) -> [u16; 4] {
    let mut parts = [0u16; 4];
    for (slot, piece) in parts.iter_mut().zip(version.split('.')) {
        let digits: String = piece.chars().take_while(char::is_ascii_digit).collect();
        *slot = digits.parse().unwrap_or(0);
    }
    parts
}

fn main() {
    println!("cargo:rerun-if-env-changed=CUBBY_APP_VERSION");
    if std::env::var("CARGO_CFG_TARGET_OS").as_deref() != Ok("windows") {
        return;
    }
    let version = std::env::var("CUBBY_APP_VERSION")
        .ok()
        .filter(|value| !value.trim().is_empty())
        .unwrap_or_else(|| env!("CARGO_PKG_VERSION").to_string());
    let [major, minor, patch, build] = numeric_version(&version);
    let numeric = (u64::from(major) << 48)
        | (u64::from(minor) << 32)
        | (u64::from(patch) << 16)
        | u64::from(build);
    let mut resource = winresource::WindowsResource::new();
    resource.set_language(0x0804);
    resource.set("CompanyName", "Flotiarenor");
    resource.set("FileDescription", "格子铺（Cubby）图像能力库");
    resource.set("FileVersion", &format!("{major}.{minor}.{patch}.{build}"));
    resource.set("InternalName", "cubby_image_ffi");
    resource.set("LegalCopyright", "Copyright © 2026 Flotiarenor");
    resource.set("OriginalFilename", "cubby_image_ffi.dll");
    resource.set("ProductName", "格子铺（Cubby）");
    resource.set("ProductVersion", &version);
    resource.set_version_info(winresource::VersionInfo::FILEVERSION, numeric);
    resource.set_version_info(winresource::VersionInfo::PRODUCTVERSION, numeric);
    resource.set_version_info(winresource::VersionInfo::FILETYPE, 0x2);
    if let Err(error) = resource.compile() {
        panic!("编译 Windows 版本资源失败: {error}");
    }
}
