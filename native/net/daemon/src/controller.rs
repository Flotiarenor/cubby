use std::net::Ipv4Addr;
use std::sync::atomic::{AtomicU64, Ordering};

use async_trait::async_trait;
use cubby_net_core::config::{SCHEMA_TUNNEL_V4, TunnelConfig};
use cubby_net_core::engine::{EngineError, EngineHandle, NullPacketIo, PacketIo, TunnelEngine};
use cubby_net_core::ipc::{ErrorCode, IpcError, TunnelController};
use serde_json::Value;
use tokio::sync::Mutex;
use tokio::task::JoinHandle;

use crate::tun_io::{AddressSyncError, TunDeviceHandle, TunPacketIo};

struct InterfaceParams {
    interface_name: String,
    bindings: Vec<(Ipv4Addr, u8)>,
    mtu: u16,
    listen_port: u16,
}

struct RunningEngine {
    handle: EngineHandle,
    join: JoinHandle<()>,
    tun_handle: Option<TunDeviceHandle>,
    configured_listen_port: u16,
    params: InterfaceParams,
    degraded: bool,
}

impl RunningEngine {
    fn can_hot_reconcile(&self, config: &TunnelConfig) -> bool {
        if self.degraded {
            return false;
        }
        let same_base = self.params.interface_name == config.interface_name
            && self.params.mtu == config.mtu
            && listen_port_matches(
                config.listen_port,
                self.configured_listen_port,
                self.params.listen_port,
            );
        if !same_base {
            return false;
        }
        if config.is_v3() {
            true
        } else {
            self.params.bindings == config.desired_ipv4_bindings()
        }
    }
}

struct DaemonState {
    engine: Option<RunningEngine>,
}

pub struct DaemonController {
    state: Mutex<DaemonState>,
    no_tun: bool,
    config_seq: AtomicU64,
}

impl DaemonController {
    pub fn new(no_tun: bool) -> Self {
        Self {
            state: Mutex::new(DaemonState { engine: None }),
            no_tun,
            config_seq: AtomicU64::new(0),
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

fn map_engine_error(error: EngineError, is_v3: bool) -> IpcError {
    match error {
        EngineError::Config(error) => IpcError::new(
            if is_v3 {
                ErrorCode::InvalidConfig
            } else {
                ErrorCode::BadRequest
            },
            error.to_string(),
        ),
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

fn apply_result(
    listen_port: u16,
    peer_count: usize,
    config_id: u64,
    active_spaces: usize,
) -> Value {
    serde_json::json!({
        "running": true,
        "listen_port": listen_port,
        "peer_count": peer_count,
        "applied_config_id": config_id,
        "active_spaces": active_spaces,
    })
}

async fn start_engine(config: TunnelConfig, no_tun: bool) -> Result<RunningEngine, IpcError> {
    let is_v3 = config.is_v3();
    let configured_listen_port = config.listen_port;
    let interface_name = config.interface_name.clone();
    let bindings = config.desired_ipv4_bindings();
    let mtu = config.mtu;
    let (packet_io, tun_handle): (Box<dyn PacketIo>, Option<TunDeviceHandle>) = if no_tun {
        (Box::new(NullPacketIo), None)
    } else {
        let (io, handle) = TunPacketIo::create(&config).map_err(|error| {
            IpcError::new(
                if is_v3 {
                    ErrorCode::ApplyFailedRolledBack
                } else {
                    ErrorCode::TunError
                },
                format!("failed to create TUN interface: {error}"),
            )
        })?;
        (Box::new(io), Some(handle))
    };
    let engine = TunnelEngine::bind(config, packet_io)
        .await
        .map_err(|e| map_engine_error(e, is_v3))?;
    let listen_port = engine.local_addr().port();
    let handle = engine.handle();
    let join = tokio::spawn(engine.run());
    Ok(RunningEngine {
        handle,
        join,
        tun_handle,
        configured_listen_port,
        params: InterfaceParams {
            interface_name,
            bindings,
            mtu,
            listen_port,
        },
        degraded: false,
    })
}

async fn stop_running_engine(running: RunningEngine) {
    let RunningEngine {
        handle,
        join,
        tun_handle,
        ..
    } = running;
    let _ = handle.stop().await;
    let _ = join.await;
    drop(tun_handle);
}

#[async_trait]
impl TunnelController for DaemonController {
    async fn ping(&self) -> Result<Value, IpcError> {
        let mut state = self.state.lock().await;
        clear_finished_engine(&mut state);
        Ok(cubby_net_core::ipc::ping_result(state.engine.is_some()))
    }

    async fn apply_config(&self, config: TunnelConfig) -> Result<Value, IpcError> {
        if let Some(schema) = config.schema.as_deref() {
            if schema != SCHEMA_TUNNEL_V4 {
                return Err(IpcError::new(
                    ErrorCode::UnsupportedSchema,
                    format!("unsupported tunnel schema: {schema:?}"),
                ));
            }
        }
        let is_v3 = config.is_v3();
        config.validate().map_err(|error| {
            IpcError::new(
                if is_v3 {
                    ErrorCode::InvalidConfig
                } else {
                    ErrorCode::BadRequest
                },
                format!("invalid config: {error}"),
            )
        })?;

        let mut state = self.state.lock().await;
        clear_finished_engine(&mut state);

        // Empty-space lifecycle (`cubby.netd.tunnel/4`): stop WireGuard engine and destroy
        // `cubby0` adapter completely when zero virtual spaces are enabled.
        if config.should_destroy_interface() {
            if let Some(running) = state.engine.take() {
                stop_running_engine(running).await;
            }
            let config_id = self.config_seq.fetch_add(1, Ordering::Relaxed) + 1;
            return Ok(serde_json::json!({
                "running": false,
                "interface_destroyed": true,
                "applied_config_id": config_id,
                "active_spaces": 0,
                "peer_count": 0,
            }));
        }

        let peer_count = config.peers.len();
        let desired_bindings = config.desired_ipv4_bindings();
        let active_spaces = config.enabled_virtual_spaces().len();

        let can_hot = state
            .engine
            .as_ref()
            .is_some_and(|running| running.can_hot_reconcile(&config));
        if can_hot {
            let (listen_port, handle, prev_bindings, tun_handle) = {
                let running = state.engine.as_ref().expect("checked Some");
                (
                    running.params.listen_port,
                    running.handle.clone(),
                    running.params.bindings.clone(),
                    running.tun_handle.clone(),
                )
            };
            if let Some(ref th) = tun_handle {
                if let Err(sync_err) = th.reconcile_bindings(&prev_bindings, &desired_bindings) {
                    return match sync_err {
                        AddressSyncError::RolledBack(msg) => {
                            Err(IpcError::new(ErrorCode::ApplyFailedRolledBack, msg))
                        }
                        AddressSyncError::RollbackIncomplete {
                            error,
                            actual_addresses,
                        } => {
                            if let Some(running) = state.engine.as_mut() {
                                running.degraded = true;
                            }
                            Err(IpcError::new(
                                ErrorCode::ApplyDegraded,
                                format!(
                                    "{error} (rollback=incomplete, actual={actual_addresses:?})"
                                ),
                            ))
                        }
                    };
                }
            }
            if let Err(err) = handle.reconcile(config.clone()).await {
                if let Some(ref th) = tun_handle {
                    if !th.rollback_added(&prev_bindings, &desired_bindings) {
                        if let Some(running) = state.engine.as_mut() {
                            running.degraded = true;
                        }
                        return Err(IpcError::new(
                            ErrorCode::ApplyDegraded,
                            format!("reconcile failed with incomplete address rollback: {err}"),
                        ));
                    }
                }
                return Err(IpcError::new(
                    if is_v3 {
                        ErrorCode::ApplyFailedRolledBack
                    } else {
                        ErrorCode::Internal
                    },
                    err.to_string(),
                ));
            }
            if let Some(running) = state.engine.as_mut() {
                running.configured_listen_port = config.listen_port;
                running.params.bindings = desired_bindings;
            }
            let config_id = self.config_seq.fetch_add(1, Ordering::Relaxed) + 1;
            return Ok(apply_result(
                listen_port,
                peer_count,
                config_id,
                active_spaces,
            ));
        }

        if let Some(running) = state.engine.take() {
            stop_running_engine(running).await;
        }
        let running = start_engine(config, self.no_tun).await?;
        let listen_port = running.params.listen_port;
        state.engine = Some(running);
        let config_id = self.config_seq.fetch_add(1, Ordering::Relaxed) + 1;
        Ok(apply_result(
            listen_port,
            peer_count,
            config_id,
            active_spaces,
        ))
    }

    async fn get_status(&self) -> Result<Value, IpcError> {
        let mut state = self.state.lock().await;
        clear_finished_engine(&mut state);
        if let Some(running) = state.engine.as_ref() {
            let mut status = running
                .handle
                .status()
                .await
                .map_err(|e| map_engine_error(e, false))?;
            status.degraded = running.degraded;
            status.applied_config_id = self.config_seq.load(Ordering::Relaxed);
            if let Some(ref th) = running.tun_handle {
                let actual = th.current_ipv4_addresses();
                if !actual.is_empty() {
                    for vs in &mut status.virtual_spaces {
                        vs.address_present = vs.enabled && actual.contains(&vs.local_vip);
                    }
                }
            }
            serde_json::to_value(status).map_err(|error| {
                IpcError::new(
                    ErrorCode::Internal,
                    format!("failed to serialize status: {error}"),
                )
            })
        } else {
            Ok(serde_json::json!({
                "running": false,
                "degraded": false,
                "data_plane_pq": false,
                "applied_config_id": self.config_seq.load(Ordering::Relaxed),
                "virtual_spaces": [],
                "peers": [],
            }))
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
    async fn finished_engine_is_cleared_before_commands_and_empty_v3_destroys_interface() {
        let controller = DaemonController::new(true);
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
            peers: Vec::new(),
        };
        let applied = controller
            .apply_config(config.clone())
            .await
            .expect("apply config");
        assert_eq!(applied["running"], serde_json::json!(true));

        // Empty virtual_spaces under cubby.netd.tunnel/4 must stop engine and destroy cubby0.
        let empty_v3: TunnelConfig = serde_json::from_value(serde_json::json!({
            "schema": "cubby.netd.tunnel/4",
            "interface_name": "cubby0",
            "private_key": BASE64_STANDARD.encode([1u8; 32]),
            "virtual_spaces": [
                {"space_id": "sp1", "subnet": "100.64.1.0/24", "local_vip": "100.64.1.1", "enabled": false}
            ],
            "peers": []
        }))
        .expect("parse empty v3");
        let destroyed = controller.apply_config(empty_v3).await.expect("destroy v3");
        assert_eq!(destroyed["running"], serde_json::json!(false));
        assert_eq!(destroyed["interface_destroyed"], serde_json::json!(true));
        assert!(controller.state.lock().await.engine.is_none());

        let restarted = controller
            .apply_config(config.clone())
            .await
            .expect("restart config");
        assert_eq!(restarted["running"], serde_json::json!(true));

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
    }

    #[tokio::test]
    async fn legacy_tunnel_v3_schema_returns_unsupported_schema() {
        let controller = DaemonController::new(true);
        let old: TunnelConfig = serde_json::from_value(serde_json::json!({
            "schema": "cubby.netd.tunnel/3",
            "interface_name": "cubby0",
            "private_key": BASE64_STANDARD.encode([1u8; 32]),
            "virtual_spaces": [
                {"space_id": "sp1", "subnet": "100.64.1.0/24", "local_vip": "100.64.1.1", "enabled": true}
            ],
            "peers": []
        }))
        .expect("parse legacy v3");
        let err = controller
            .apply_config(old)
            .await
            .expect_err("legacy schema must be rejected");
        assert_eq!(err.code, ErrorCode::UnsupportedSchema);
    }
}
