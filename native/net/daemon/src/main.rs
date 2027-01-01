use std::path::PathBuf;
use std::sync::Arc;

use cubby_net_core::ipc::TunnelController;
use cubby_netd::acl_win;
use cubby_netd::controller::DaemonController;
use cubby_netd::ipc_server;
use cubby_netd::service_win;

struct Cli {
    version: bool,
    no_tun: bool,
    ipc_path: PathBuf,
    check_acl: Option<PathBuf>,
    service: bool,
    install_service: bool,
    uninstall_service: bool,
    service_status: bool,
    install_dir: PathBuf,
    wintun: Option<PathBuf>,
}

fn default_ipc_path() -> PathBuf {
    if let Ok(explicit) = std::env::var("CUBBY_NETD_IPC") {
        let trimmed = explicit.trim();
        if !trimmed.is_empty() {
            return PathBuf::from(trimmed);
        }
    }
    #[cfg(windows)]
    {
        PathBuf::from(r"\\.\pipe\cubby-netd")
    }
    #[cfg(not(windows))]
    {
        let is_root = std::fs::metadata("/proc/self")
            .map(|m| {
                use std::os::unix::fs::MetadataExt;
                m.uid() == 0
            })
            .unwrap_or(false);
        if is_root {
            return PathBuf::from("/run/cubby-netd/cubby-netd.sock");
        }
        if let Ok(xdg) = std::env::var("XDG_RUNTIME_DIR") {
            let trimmed = xdg.trim();
            if !trimmed.is_empty() {
                return PathBuf::from(trimmed).join("cubby-netd.sock");
            }
        }
        PathBuf::from("/run/cubby-netd/cubby-netd.sock")
    }
}

fn parse_args<I>(args: I) -> Result<Cli, String>
where
    I: IntoIterator<Item = String>,
{
    let mut version = false;
    let mut no_tun = false;
    let mut ipc_path = default_ipc_path();
    let mut check_acl = None;
    let mut service = false;
    let mut install_service = false;
    let mut uninstall_service = false;
    let mut service_status = false;
    let mut install_dir = service_win::default_install_dir();
    let mut wintun = None;
    let args: Vec<String> = args.into_iter().collect();
    let mut index = 0;
    while index < args.len() {
        let arg = args[index].as_str();
        if let Some(path) = arg.strip_prefix("--ipc=") {
            if path.is_empty() {
                return Err("--ipc path must not be empty".to_owned());
            }
            ipc_path = PathBuf::from(path);
            index += 1;
            continue;
        }
        if let Some(path) = arg.strip_prefix("--check-acl=") {
            if path.is_empty() {
                return Err("--check-acl path must not be empty".to_owned());
            }
            check_acl = Some(PathBuf::from(path));
            index += 1;
            continue;
        }
        if let Some(path) = arg.strip_prefix("--install-dir=") {
            if path.is_empty() {
                return Err("--install-dir path must not be empty".to_owned());
            }
            install_dir = PathBuf::from(path);
            index += 1;
            continue;
        }
        if let Some(path) = arg.strip_prefix("--wintun=") {
            if path.is_empty() {
                return Err("--wintun path must not be empty".to_owned());
            }
            wintun = Some(PathBuf::from(path));
            index += 1;
            continue;
        }
        match arg {
            "--version" => version = true,
            "--foreground" => {}
            "--no-tun" => no_tun = true,
            "--service" => service = true,
            "--install-service" => install_service = true,
            "--uninstall-service" => uninstall_service = true,
            "--service-status" => service_status = true,
            "--ipc" => {
                index += 1;
                if index >= args.len() {
                    return Err("--ipc requires a path".to_owned());
                }
                if args[index].is_empty() {
                    return Err("--ipc path must not be empty".to_owned());
                }
                ipc_path = PathBuf::from(&args[index]);
            }
            "--check-acl" => {
                index += 1;
                if index >= args.len() {
                    return Err("--check-acl requires a path".to_owned());
                }
                if args[index].is_empty() {
                    return Err("--check-acl path must not be empty".to_owned());
                }
                check_acl = Some(PathBuf::from(&args[index]));
            }
            "--install-dir" => {
                index += 1;
                if index >= args.len() {
                    return Err("--install-dir requires a path".to_owned());
                }
                if args[index].is_empty() {
                    return Err("--install-dir path must not be empty".to_owned());
                }
                install_dir = PathBuf::from(&args[index]);
            }
            "--wintun" => {
                index += 1;
                if index >= args.len() {
                    return Err("--wintun requires a path".to_owned());
                }
                if args[index].is_empty() {
                    return Err("--wintun path must not be empty".to_owned());
                }
                wintun = Some(PathBuf::from(&args[index]));
            }
            other => return Err(format!("unknown argument: {other}")),
        }
        index += 1;
    }
    Ok(Cli {
        version,
        no_tun,
        ipc_path,
        check_acl,
        service,
        install_service,
        uninstall_service,
        service_status,
        install_dir,
        wintun,
    })
}

#[tokio::main]
async fn main() {
    let cli = match parse_args(std::env::args().skip(1)) {
        Ok(cli) => cli,
        Err(message) => {
            eprintln!("cubby-netd: {message}");
            std::process::exit(2);
        }
    };
    if cli.version {
        let line = cubby_net_core::version_line();
        println!("{line}");
        return;
    }
    if let Some(path) = cli.check_acl.as_deref() {
        match acl_win::verify_protected_path(path) {
            Ok(()) => {
                let display = path.display();
                println!("OK: {display}");
                return;
            }
            Err(error) => {
                eprintln!("{error}");
                std::process::exit(1);
            }
        }
    }
    if cli.service {
        if let Err(error) = service_win::run_as_service(cli.ipc_path.clone()) {
            eprintln!("cubby-netd: {error}");
            std::process::exit(1);
        }
        return;
    }
    if cli.install_service {
        if let Err(error) = service_win::install_service(&cli.install_dir, cli.wintun.as_deref()) {
            eprintln!("cubby-netd: {error}");
            std::process::exit(1);
        }
        return;
    }
    if cli.uninstall_service {
        if let Err(error) = service_win::uninstall_service(&cli.install_dir) {
            eprintln!("cubby-netd: {error}");
            std::process::exit(1);
        }
        return;
    }
    if cli.service_status {
        let report = service_win::query_service_status(&cli.install_dir);
        match serde_json::to_string(&report) {
            Ok(line) => println!("{line}"),
            Err(error) => {
                eprintln!("cubby-netd: failed to serialize service status: {error}");
                std::process::exit(1);
            }
        }
        return;
    }
    let controller: Arc<dyn TunnelController> = Arc::new(DaemonController::new(cli.no_tun));
    let ipc_display = cli.ipc_path.display();
    eprintln!("cubby-netd listening on {ipc_display}");
    tokio::select! {
        result = ipc_server::serve(&cli.ipc_path, controller) => {
            if let Err(error) = result {
                eprintln!("cubby-netd IPC server error: {error}");
                std::process::exit(1);
            }
        }
        _ = tokio::signal::ctrl_c() => {
            eprintln!("cubby-netd shutting down");
        }
    }
}

#[cfg(test)]
mod tests {
    use std::net::Ipv4Addr;

    use base64::prelude::*;
    use cubby_net_core::config::{PeerConfig, TunnelConfig};

    use super::*;

    #[test]
    fn version_line_matches_cli_contract() {
        assert_eq!(
            cubby_net_core::version_line(),
            "cubby-netd 0.1.0 (protocol 1)"
        );
    }

    #[test]
    fn parses_cli_flags() {
        let cli = parse_args([
            "--foreground".to_owned(),
            "--no-tun".to_owned(),
            "--ipc".to_owned(),
            "pipe-path".to_owned(),
        ])
        .expect("valid args");
        assert!(!cli.version);
        assert!(cli.no_tun);
        assert_eq!(cli.ipc_path, PathBuf::from("pipe-path"));
        assert!(cli.check_acl.is_none());
        assert!(!cli.service);
        assert!(!cli.install_service);
        assert!(!cli.uninstall_service);
        assert!(!cli.service_status);
        assert_eq!(cli.install_dir, service_win::default_install_dir());
        assert!(cli.wintun.is_none());

        let cli = parse_args(["--version".to_owned()]).expect("version args");
        assert!(cli.version);

        let cli = parse_args(["--ipc=/tmp/custom.sock".to_owned()]).expect("ipc equals form");
        assert_eq!(cli.ipc_path, PathBuf::from("/tmp/custom.sock"));

        let args = ["--check-acl".to_owned(), "C:\\Windows".to_owned()];
        let cli = parse_args(args).expect("acl args");
        assert_eq!(cli.check_acl, Some(PathBuf::from("C:\\Windows")));

        let cli = parse_args(["--check-acl=C:\\Windows".to_owned()]).expect("acl equals form");
        assert_eq!(cli.check_acl, Some(PathBuf::from("C:\\Windows")));

        assert!(parse_args(["--ipc".to_owned()]).is_err());
        assert!(parse_args(["--ipc=".to_owned()]).is_err());
        assert!(parse_args(["--check-acl".to_owned()]).is_err());
        assert!(parse_args(["--check-acl=".to_owned()]).is_err());
        assert!(parse_args(["--unknown".to_owned()]).is_err());
    }

    #[test]
    fn parses_service_cli_flags() {
        let cli = parse_args(["--service".to_owned()]).expect("service args");
        assert!(cli.service);
        assert!(!cli.install_service);
        assert!(!cli.uninstall_service);
        assert!(!cli.service_status);

        let cli = parse_args([
            "--install-service".to_owned(),
            "--install-dir".to_owned(),
            r"C:\Custom\net".to_owned(),
            "--wintun".to_owned(),
            r"C:\wintun\wintun.dll".to_owned(),
        ])
        .expect("install service args");
        assert!(cli.install_service);
        assert_eq!(cli.install_dir, PathBuf::from(r"C:\Custom\net"));
        assert_eq!(cli.wintun, Some(PathBuf::from(r"C:\wintun\wintun.dll")));

        let cli = parse_args([
            "--install-service".to_owned(),
            r"--install-dir=C:\Custom\net".to_owned(),
            r"--wintun=C:\wintun\wintun.dll".to_owned(),
        ])
        .expect("install service equals args");
        assert_eq!(cli.install_dir, PathBuf::from(r"C:\Custom\net"));
        assert_eq!(cli.wintun, Some(PathBuf::from(r"C:\wintun\wintun.dll")));

        let cli = parse_args(["--uninstall-service".to_owned()]).expect("uninstall service args");
        assert!(cli.uninstall_service);

        let cli = parse_args(["--service-status".to_owned()]).expect("service status args");
        assert!(cli.service_status);
        assert_eq!(cli.install_dir, service_win::default_install_dir());

        assert!(parse_args(["--install-dir".to_owned()]).is_err());
        assert!(parse_args(["--install-dir=".to_owned()]).is_err());
        assert!(parse_args(["--install-dir".to_owned(), String::new()]).is_err());
        assert!(parse_args(["--wintun".to_owned()]).is_err());
        assert!(parse_args(["--wintun=".to_owned()]).is_err());
        assert!(parse_args(["--wintun".to_owned(), String::new()]).is_err());
    }

    #[tokio::test]
    async fn ping_apply_and_idempotent_stop() {
        let controller = DaemonController::new(true);
        let ping = controller.ping().await.expect("ping");
        assert_eq!(ping["version"], serde_json::json!(cubby_net_core::VERSION));
        assert_eq!(
            ping["protocol"],
            serde_json::json!(cubby_net_core::PROTOCOL_MAJOR)
        );
        assert_eq!(
            ping["platform"],
            serde_json::json!(cubby_net_core::platform_key())
        );
        assert_eq!(ping["running"], serde_json::json!(false));

        let stopped = controller.stop_tunnel().await.expect("idempotent stop");
        assert_eq!(stopped, serde_json::json!({ "running": false }));

        let config = TunnelConfig {
            schema: None,
            interface_name: "cubby0".to_owned(),
            private_key: BASE64_STANDARD.encode([1u8; 32]),
            virtual_ip: Ipv4Addr::new(10, 0, 0, 1),
            prefix_len: 24,
            mtu: 1420,
            listen_port: 0,
            enable_forward: false,
            virtual_spaces: Vec::new(),
            peers: vec![PeerConfig {
                device_id: "peer-a".to_owned(),
                device_key_fp: None,
                public_key: BASE64_STANDARD.encode([2u8; 32]),
                preshared_key: None,
                psk_epoch: None,
                endpoint: None,
                allowed_ips: vec!["10.0.0.2/32".into()],
                persistent_keepalive_secs: None,
            }],
        };
        let applied = controller
            .apply_config(config.clone())
            .await
            .expect("apply config");
        assert_eq!(applied["running"], serde_json::json!(true));
        assert_eq!(applied["peer_count"], serde_json::json!(1));
        let listen_port = applied["listen_port"].as_u64().expect("listen port");
        assert_ne!(listen_port, 0);

        let ping = controller.ping().await.expect("ping running");
        assert_eq!(ping["running"], serde_json::json!(true));

        let reconciled = controller
            .apply_config(config.clone())
            .await
            .expect("hot reconcile");
        assert_eq!(reconciled["running"], serde_json::json!(true));
        assert_eq!(reconciled["peer_count"], serde_json::json!(1));
        assert_eq!(reconciled["listen_port"], applied["listen_port"]);

        let mut rebuilt_config = config;
        rebuilt_config.mtu = 1400;
        let rebuilt = controller
            .apply_config(rebuilt_config)
            .await
            .expect("rebuild config");
        assert_eq!(rebuilt["running"], serde_json::json!(true));
        assert_eq!(rebuilt["peer_count"], serde_json::json!(1));

        let stopped = controller.stop_tunnel().await.expect("stop");
        assert_eq!(stopped, serde_json::json!({ "running": false }));
        let ping = controller.ping().await.expect("ping stopped");
        assert_eq!(ping["running"], serde_json::json!(false));
        let stopped = controller
            .stop_tunnel()
            .await
            .expect("second idempotent stop");
        assert_eq!(stopped, serde_json::json!({ "running": false }));
    }
}
