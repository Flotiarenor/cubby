use std::io;
use std::net::{IpAddr, Ipv4Addr};
use std::sync::Arc;

use async_trait::async_trait;
use cubby_net_core::config::TunnelConfig;
use cubby_net_core::engine::PacketIo;
use tun_rs::{AsyncDevice, DeviceBuilder};

#[derive(Debug)]
pub enum AddressSyncError {
    RolledBack(String),
    RollbackIncomplete {
        error: String,
        actual_addresses: Vec<Ipv4Addr>,
    },
}

#[derive(Clone)]
pub struct TunDeviceHandle {
    device: Arc<AsyncDevice>,
}

impl TunDeviceHandle {
    pub fn current_ipv4_addresses(&self) -> Vec<Ipv4Addr> {
        #[cfg(any(windows, target_os = "linux"))]
        {
            self.device
                .addresses()
                .unwrap_or_default()
                .into_iter()
                .filter_map(|ip| match ip {
                    IpAddr::V4(v4) => Some(v4),
                    IpAddr::V6(_) => None,
                })
                .collect()
        }
        #[cfg(not(any(windows, target_os = "linux")))]
        {
            Vec::new()
        }
    }

    /// Reconciles additional IPv4 `/24` bindings on `cubby0` with add-first ordering
    /// (avoiding transient 0-IP state on Windows) and reverse rollback on failure.
    pub fn reconcile_bindings(
        &self,
        current: &[(Ipv4Addr, u8)],
        desired: &[(Ipv4Addr, u8)],
    ) -> Result<(), AddressSyncError> {
        #[cfg(not(any(windows, target_os = "linux")))]
        {
            let _ = (current, desired);
            Ok(())
        }
        #[cfg(any(windows, target_os = "linux"))]
        {
            let to_add: Vec<(Ipv4Addr, u8)> = desired
                .iter()
                .copied()
                .filter(|item| !current.contains(item))
                .collect();
            let to_remove: Vec<(Ipv4Addr, u8)> = current
                .iter()
                .copied()
                .filter(|item| !desired.contains(item))
                .collect();

            let mut added: Vec<Ipv4Addr> = Vec::with_capacity(to_add.len());
            for (vip, prefix) in to_add {
                if let Err(err) = self.device.add_address_v4(vip, prefix) {
                    let mut rollback_ok = true;
                    for &prev_vip in added.iter().rev() {
                        if self.device.remove_address(IpAddr::V4(prev_vip)).is_err() {
                            rollback_ok = false;
                        }
                    }
                    let msg = format!("failed to bind {vip}/{prefix} on TUN interface: {err}");
                    if rollback_ok {
                        return Err(AddressSyncError::RolledBack(msg));
                    }
                    return Err(AddressSyncError::RollbackIncomplete {
                        error: msg,
                        actual_addresses: self.current_ipv4_addresses(),
                    });
                }
                added.push(vip);
            }

            for (old_vip, _) in to_remove {
                if let Err(err) = self.device.remove_address(IpAddr::V4(old_vip)) {
                    return Err(AddressSyncError::RollbackIncomplete {
                        error: format!("failed to remove old VIP {old_vip}: {err}"),
                        actual_addresses: self.current_ipv4_addresses(),
                    });
                }
            }
            Ok(())
        }
    }

    pub fn rollback_added(
        &self,
        previous: &[(Ipv4Addr, u8)],
        attempted: &[(Ipv4Addr, u8)],
    ) -> bool {
        #[cfg(not(any(windows, target_os = "linux")))]
        {
            let _ = (previous, attempted);
            true
        }
        #[cfg(any(windows, target_os = "linux"))]
        {
            let mut ok = true;
            for &(vip, _) in attempted.iter().rev() {
                if !previous.iter().any(|&(p, _)| p == vip)
                    && self.device.remove_address(IpAddr::V4(vip)).is_err()
                {
                    ok = false;
                }
            }
            ok
        }
    }
}

pub struct TunPacketIo {
    device: Arc<AsyncDevice>,
}

impl TunPacketIo {
    pub fn create(config: &TunnelConfig) -> io::Result<(Self, TunDeviceHandle)> {
        let bindings = config.desired_ipv4_bindings();
        let &(first_vip, first_prefix) = bindings.first().ok_or_else(|| {
            io::Error::new(
                io::ErrorKind::InvalidInput,
                "cannot create TUN interface without at least one active IPv4 binding",
            )
        })?;
        let device = Arc::new(
            DeviceBuilder::new()
                .name(config.interface_name.clone())
                .ipv4(first_vip, first_prefix, None)
                .mtu(config.mtu)
                .build_async()?,
        );
        #[cfg(any(windows, target_os = "linux"))]
        for &(vip, prefix) in bindings.iter().skip(1) {
            device.add_address_v4(vip, prefix)?;
        }
        let handle = TunDeviceHandle {
            device: Arc::clone(&device),
        };
        Ok((Self { device }, handle))
    }
}

#[async_trait]
impl PacketIo for TunPacketIo {
    async fn recv_packet(&self) -> io::Result<Vec<u8>> {
        let mut buffer = vec![0u8; 65_535 + 64];
        let length = self.device.recv(&mut buffer).await?;
        buffer.truncate(length);
        Ok(buffer)
    }

    async fn send_packet(&self, packet: &[u8]) -> io::Result<()> {
        let _ = self.device.send(packet).await?;
        Ok(())
    }
}
