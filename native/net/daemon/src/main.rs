use std::net::Ipv4Addr;
use std::path::PathBuf;
use std::sync::Arc;

use async_trait::async_trait;
use cubby_net_core::config::TunnelConfig;
use cubby_net_core::engine::{EngineError, EngineHandle, NullPacketIo, PacketIo, TunnelEngine};
use cubby_net_core::ipc::{ErrorCode, IpcError, TunnelController};
use cubby_netd::acl_win;
use cubby_netd::ipc_server;
use cubby_netd::tun_io::TunPacketIo;
use serde_json::Value;
use tokio::sync::Mutex;
use tokio::task::JoinHandle;

struct Cli {
    version: bool,
    no_tun: bool,
    ipc_path: PathBuf,
    check_acl: Option<PathBuf>,
}

struct InterfaceParams {
    interface_name: String,
    virtual_ip: Ipv4Addr,
    prefix_len: u8,
    mtu: u16,
    listen_port: u16,
}

struct RunningEngine {
    handle: EngineHandle,
    join: JoinHandle<()>,
    configured_listen_port: u16,
    params: InterfaceParams,
}

impl RunningEngine {
    fn matches_interface(&self, config: &TunnelConfig) -> bool {
        self.params.interface_name == config.interface_name
            && self.params.virtual_ip == config.virtual_ip
            && self.params.prefix_len == config.prefix_len
            && self.params.mtu == config.mtu
            && listen_port_matches(
                config.listen_port,
                self.configured_listen_port,
                self.params.listen_port,
            )
    }
}

struct DaemonState {
    engine: Option<RunningEngine>,
}

struct DaemonController {
    state: Mutex<DaemonState>,
    no_tun: bool,
}

impl DaemonController {
    fn new(no_tun: bool) -> Self {
        Self {
            state: Mutex::new(DaemonState { engine: None }),
            no_tun,
        }
    }
}

fn map_engine_error(error: EngineError) -> IpcError {
    match error {
        EngineError::Config(error) => IpcError::new(ErrorCode::BadRequest, error.to_string()),
        EngineError::Io(error) => {
            IpcError::new(ErrorCode::Internal, format!("network error: {error}"))
        }
        EngineError::Stopped => {
            IpcError::new(ErrorCode::NotRunning, "tunnel engine is not running")
        }
    }
}

fn listen_port_matches(requested: u16, previous_requested: u16, actual: u16) -> bool {
    if requested == 0 {
        previous_requested == 0
    } else {
        requested == actual
    }
}

fn apply_result(listen_port: u16, peer_count: usize) -> Value {
    serde_json::json!({
        "running": true,
        "listen_port": listen_port,
        "peer_count": peer_count,
    })
}

async fn start_engine(config: TunnelConfig, no_tun: bool) -> Result<RunningEngine, IpcError> {
    let configured_listen_port = config.listen_port;
    let interface_name = config.interface_name.clone();
    let virtual_ip = config.virtual_ip;
    let prefix_len = config.prefix_len;
    let mtu = config.mtu;
    let packet_io: Box<dyn PacketIo> = if no_tun {
        Box::new(NullPacketIo)
    } else {
        Box::new(TunPacketIo::create(&config).map_err(|error| {
            IpcError::new(
                ErrorCode::TunError,
                format!("failed to create TUN interface: {error}"),
            )
        })?)
    };
    let engine = TunnelEngine::bind(config, packet_io)
        .await
        .map_err(map_engine_error)?;
    let listen_port = engine.local_addr().port();
    let handle = engine.handle();
    let join = tokio::spawn(engine.run());
    Ok(RunningEngine {
        handle,
        join,
        configured_listen_port,
        params: InterfaceParams {
            interface_name,
            virtual_ip,
            prefix_len,
            mtu,
            listen_port,
        },
    })
}

async fn stop_running_engine(running: RunningEngine) {
    let RunningEngine { handle, join, .. } = running;
    let _ = handle.stop().await;
    let _ = join.await;
}

#[async_trait]
impl TunnelController for DaemonController {
    async fn ping(&self) -> Result<Value, IpcError> {
        let state = self.state.lock().await;
        Ok(cubby_net_core::ipc::ping_result(state.engine.is_some()))
    }

    async fn apply_config(&self, config: TunnelConfig) -> Result<Value, IpcError> {
        config.validate().map_err(|error| {
            IpcError::new(ErrorCode::BadRequest, format!("invalid config: {error}"))
        })?;
        let peer_count = config.peers.len();
        let mut state = self.state.lock().await;
        let hot = state.engine.as_ref().map(|running| {
            (
                running.matches_interface(&config),
                running.params.listen_port,
                running.handle.clone(),
            )
        });
        if let Some((true, listen_port, handle)) = hot {
            handle
                .reconcile(config.clone())
                .await
                .map_err(map_engine_error)?;
            if let Some(running) = state.engine.as_mut() {
                running.configured_listen_port = config.listen_port;
            }
            return Ok(apply_result(listen_port, peer_count));
        }
        if let Some(running) = state.engine.take() {
            stop_running_engine(running).await;
        }
        let running = start_engine(config, self.no_tun).await?;
        let listen_port = running.params.listen_port;
        state.engine = Some(running);
        Ok(apply_result(listen_port, peer_count))
    }

    async fn get_status(&self) -> Result<Value, IpcError> {
        let state = self.state.lock().await;
        if let Some(running) = state.engine.as_ref() {
            let status = running.handle.status().await.map_err(map_engine_error)?;
            serde_json::to_value(status).map_err(|error| {
                IpcError::new(
                    ErrorCode::Internal,
                    format!("failed to serialize status: {error}"),
                )
            })
        } else {
            Ok(serde_json::json!({ "running": false }))
        }
    }

    async fn stop_tunnel(&self) -> Result<Value, IpcError> {
        let mut state = self.state.lock().await;
        if let Some(running) = state.engine.take() {
            stop_running_engine(running).await;
        }
        Ok(serde_json::json!({ "running": false }))
    }
}

fn default_ipc_path() -> PathBuf {
    #[cfg(windows)]
    {
        PathBuf::from(r"\\.\pipe\cubby-netd")
    }
    #[cfg(not(windows))]
    {
        PathBuf::from("/tmp/cubby-netd.sock")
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
        match arg {
            "--version" => version = true,
            "--foreground" => {}
            "--no-tun" => no_tun = true,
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
            other => return Err(format!("unknown argument: {other}")),
        }
        index += 1;
    }
    Ok(Cli {
        version,
        no_tun,
        ipc_path,
        check_acl,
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
    use super::*;
    use base64::prelude::*;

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
            interface_name: "cubby0".to_owned(),
            private_key: BASE64_STANDARD.encode([1u8; 32]),
            virtual_ip: Ipv4Addr::new(10, 0, 0, 1),
            prefix_len: 24,
            mtu: 1420,
            listen_port: 0,
            enable_forward: false,
            peers: vec![cubby_net_core::config::PeerConfig {
                device_id: "peer-a".to_owned(),
                public_key: BASE64_STANDARD.encode([2u8; 32]),
                preshared_key: None,
                endpoint: None,
                allowed_ips: vec!["10.0.0.2/32".to_owned()],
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
