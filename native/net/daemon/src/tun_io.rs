use std::io;

use async_trait::async_trait;
use cubby_net_core::config::TunnelConfig;
use cubby_net_core::engine::PacketIo;
use tun_rs::{AsyncDevice, DeviceBuilder};

pub struct TunPacketIo {
    device: AsyncDevice,
}

impl TunPacketIo {
    pub fn create(config: &TunnelConfig) -> io::Result<Self> {
        let device = DeviceBuilder::new()
            .name(config.interface_name.clone())
            .ipv4(config.virtual_ip, config.prefix_len, None)
            .mtu(config.mtu)
            .build_async()?;
        Ok(Self { device })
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
