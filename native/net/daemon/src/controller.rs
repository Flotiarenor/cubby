use std::net::Ipv4Addr;

use async_trait::async_trait;
use cubby_net_core::config::TunnelConfig;
use cubby_net_core::engine::{EngineError, EngineHandle, NullPacketIo, PacketIo, TunnelEngine};
use cubby_net_core::ipc::{ErrorCode, IpcError, TunnelController};
use serde_json::Value;
use tokio::sync::Mutex;
use tokio::task::JoinHandle;

use crate::tun_io::TunPacketIo;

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

pub struct DaemonController {
    state: Mutex<DaemonState>,
    no_tun: bool,
}

impl DaemonController {
    pub fn new(no_tun: bool) -> Self {
        Self {
            state: Mutex::new(DaemonState { engine: None }),
            no_tun,
        }
    }
}

fn clear_finished_engine(state: &mut DaemonState) {
    let finished = state
        .engine
        .as_ref()
        .is_some_and(|running| running.join.is_finished());
    if finished {
        state.engine = None;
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
        let mut state = self.state.lock().await;
        clear_finished_engine(&mut state);
        Ok(cubby_net_core::ipc::ping_result(state.engine.is_some()))
    }

    async fn apply_config(&self, config: TunnelConfig) -> Result<Value, IpcError> {
        config.validate().map_err(|error| {
            IpcError::new(ErrorCode::BadRequest, format!("invalid config: {error}"))
        })?;
        let peer_count = config.peers.len();
        let mut state = self.state.lock().await;
        clear_finished_engine(&mut state);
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
        let mut state = self.state.lock().await;
        clear_finished_engine(&mut state);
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

#[cfg(test)]
mod tests {
    use std::net::Ipv4Addr;

    use base64::prelude::*;

    use super::*;

    async fn engine_task_finished(controller: &DaemonController) -> bool {
        let state = controller.state.lock().await;
        state
            .engine
            .as_ref()
            .is_some_and(|running| running.join.is_finished())
    }

    #[tokio::test]
    async fn finished_engine_is_cleared_before_commands() {
        let controller = DaemonController::new(true);
        let config = TunnelConfig {
            interface_name: "cubby0".to_owned(),
            private_key: BASE64_STANDARD.encode([1u8; 32]),
            virtual_ip: Ipv4Addr::new(10, 0, 0, 1),
            prefix_len: 24,
            mtu: 1420,
            listen_port: 0,
            enable_forward: false,
            peers: Vec::new(),
        };
        let applied = controller
            .apply_config(config.clone())
            .await
            .expect("apply config");
        assert_eq!(applied["running"], serde_json::json!(true));

        {
            let state = controller.state.lock().await;
            let running = state.engine.as_ref().expect("running engine");
            running.join.abort();
        }
        let deadline = tokio::time::Instant::now() + std::time::Duration::from_secs(5);
        while !engine_task_finished(&controller).await {
            assert!(tokio::time::Instant::now() < deadline);
            tokio::time::sleep(std::time::Duration::from_millis(10)).await;
        }

        let ping = controller.ping().await.expect("ping after crash");
        assert_eq!(ping["running"], serde_json::json!(false));
        assert!(controller.state.lock().await.engine.is_none());

        let restarted = controller
            .apply_config(config)
            .await
            .expect("restart config");
        assert_eq!(restarted["running"], serde_json::json!(true));
        let ping = controller.ping().await.expect("ping restarted");
        assert_eq!(ping["running"], serde_json::json!(true));
        controller.stop_tunnel().await.expect("stop");
    }
}
