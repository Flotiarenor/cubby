//! Binary Multiplexed Hybrid Frame codec, priority scheduler (anti-HoL blocking),
//! and bounded in-flight RPC backpressure.
//!
//! Wire layout (16-byte fixed header + UTF-8 JSON header + raw binary payload):
//! `magic(1B: 0x43 'C') | version(1B: 0x01) | frame_type(1B) | flags(1B) | stream_id(4B BE) | header_len(4B BE) | payload_len(4B BE)`
//! followed by `header_bytes` (`<= 1 MiB`) and `raw_payload_bytes` (`<= 4 MiB`, zero Base64).

use std::collections::VecDeque;
use std::fmt;
use std::io;
use std::sync::Arc;

use serde_json::Value;
use tokio::io::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt};
use tokio::sync::{Notify, OwnedSemaphorePermit, Semaphore};

pub const FRAME_MAGIC: u8 = 0x43; // 'C'
pub const FRAME_VERSION: u8 = 0x01;
pub const HEADER_WIRE_LEN: usize = 16;
pub const MAX_HEADER_BYTES: usize = 1024 * 1024; // 1 MiB
pub const MAX_PAYLOAD_BYTES: usize = 4 * 1024 * 1024; // 4 MiB
pub const DEFAULT_FILE_CHUNK_BYTES: usize = 256 * 1024; // 256 KiB
pub const MAX_INFLIGHT_RPCS: usize = 16;

pub const FLAG_FIN: u8 = 0x01;
pub const FLAG_ERR: u8 = 0x02;
pub const FLAG_PRIO: u8 = 0x04;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
#[repr(u8)]
pub enum FrameType {
    Auth = 1,
    Control = 2,
    Data = 3,
    Event = 4,
}

impl FrameType {
    pub fn from_u8(value: u8) -> Result<Self, FrameError> {
        match value {
            1 => Ok(Self::Auth),
            2 => Ok(Self::Control),
            3 => Ok(Self::Data),
            4 => Ok(Self::Event),
            other => Err(FrameError::Protocol(format!(
                "unknown frame_type: 0x{other:02x}"
            ))),
        }
    }
}

#[derive(Debug)]
pub enum FrameError {
    Io(io::Error),
    Eof,
    HeaderTooLarge(usize),
    PayloadTooLarge(usize),
    Protocol(String),
}

impl fmt::Display for FrameError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Io(err) => write!(f, "I/O error: {err}"),
            Self::Eof => f.write_str("unexpected EOF"),
            Self::HeaderTooLarge(len) => {
                write!(f, "frame header {len} exceeds {MAX_HEADER_BYTES} bytes")
            }
            Self::PayloadTooLarge(len) => {
                write!(f, "frame payload {len} exceeds {MAX_PAYLOAD_BYTES} bytes")
            }
            Self::Protocol(msg) => f.write_str(msg),
        }
    }
}

impl std::error::Error for FrameError {}

impl From<io::Error> for FrameError {
    fn from(error: io::Error) -> Self {
        Self::Io(error)
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct HybridFrame {
    pub frame_type: FrameType,
    pub flags: u8,
    pub stream_id: u32,
    pub header: Value,
    pub payload: Vec<u8>,
}

impl HybridFrame {
    pub fn auth(header: Value) -> Self {
        Self {
            frame_type: FrameType::Auth,
            flags: FLAG_FIN | FLAG_PRIO,
            stream_id: 0,
            header,
            payload: Vec::new(),
        }
    }

    pub fn control(stream_id: u32, header: Value, fin: bool) -> Self {
        let mut flags = FLAG_PRIO;
        if fin {
            flags |= FLAG_FIN;
        }
        Self {
            frame_type: FrameType::Control,
            flags,
            stream_id,
            header,
            payload: Vec::new(),
        }
    }

    pub fn data(stream_id: u32, header: Value, payload: Vec<u8>, fin: bool) -> Self {
        let flags = if fin { FLAG_FIN } else { 0 };
        Self {
            frame_type: FrameType::Data,
            flags,
            stream_id,
            header,
            payload,
        }
    }

    pub fn is_priority(&self) -> bool {
        (self.flags & FLAG_PRIO) != 0
            || self.payload.is_empty()
            || matches!(
                self.frame_type,
                FrameType::Auth | FrameType::Control | FrameType::Event
            )
    }

    pub fn is_fin(&self) -> bool {
        (self.flags & FLAG_FIN) != 0
    }

    pub fn encode(&self) -> Result<Vec<u8>, FrameError> {
        let header_bytes = serde_json::to_vec(&self.header)
            .map_err(|e| FrameError::Protocol(format!("serialize frame header: {e}")))?;
        if header_bytes.len() > MAX_HEADER_BYTES {
            return Err(FrameError::HeaderTooLarge(header_bytes.len()));
        }
        if self.payload.len() > MAX_PAYLOAD_BYTES {
            return Err(FrameError::PayloadTooLarge(self.payload.len()));
        }
        let mut out = Vec::with_capacity(HEADER_WIRE_LEN + header_bytes.len() + self.payload.len());
        out.push(FRAME_MAGIC);
        out.push(FRAME_VERSION);
        out.push(self.frame_type as u8);
        out.push(self.flags);
        out.extend_from_slice(&self.stream_id.to_be_bytes());
        out.extend_from_slice(&(header_bytes.len() as u32).to_be_bytes());
        out.extend_from_slice(&(self.payload.len() as u32).to_be_bytes());
        out.extend_from_slice(&header_bytes);
        out.extend_from_slice(&self.payload);
        Ok(out)
    }
}

pub async fn write_frame<W: AsyncWrite + Unpin>(
    writer: &mut W,
    frame: &HybridFrame,
) -> Result<(), FrameError> {
    let encoded = frame.encode()?;
    writer.write_all(&encoded).await?;
    writer.flush().await?;
    Ok(())
}

pub async fn read_frame<R: AsyncRead + Unpin>(
    reader: &mut R,
) -> Result<Option<HybridFrame>, FrameError> {
    let mut prefix = [0u8; HEADER_WIRE_LEN];
    match reader.read(&mut prefix[..1]).await? {
        0 => return Ok(None),
        1 => {}
        _ => unreachable!(),
    }
    if let Err(err) = reader.read_exact(&mut prefix[1..]).await {
        if err.kind() == io::ErrorKind::UnexpectedEof {
            return Err(FrameError::Eof);
        }
        return Err(FrameError::Io(err));
    }
    if prefix[0] != FRAME_MAGIC {
        return Err(FrameError::Protocol(format!(
            "invalid frame magic: 0x{:02x}",
            prefix[0]
        )));
    }
    if prefix[1] != FRAME_VERSION {
        return Err(FrameError::Protocol(format!(
            "unsupported frame version: {}",
            prefix[1]
        )));
    }
    let frame_type = FrameType::from_u8(prefix[2])?;
    let flags = prefix[3];
    let stream_id = u32::from_be_bytes([prefix[4], prefix[5], prefix[6], prefix[7]]);
    let header_len = u32::from_be_bytes([prefix[8], prefix[9], prefix[10], prefix[11]]) as usize;
    let payload_len = u32::from_be_bytes([prefix[12], prefix[13], prefix[14], prefix[15]]) as usize;

    if header_len > MAX_HEADER_BYTES {
        return Err(FrameError::HeaderTooLarge(header_len));
    }
    if payload_len > MAX_PAYLOAD_BYTES {
        return Err(FrameError::PayloadTooLarge(payload_len));
    }

    let mut header_bytes = vec![0u8; header_len];
    if header_len > 0 {
        reader.read_exact(&mut header_bytes).await.map_err(|e| {
            if e.kind() == io::ErrorKind::UnexpectedEof {
                FrameError::Eof
            } else {
                FrameError::Io(e)
            }
        })?;
    }
    let header: Value = if header_len == 0 {
        Value::Null
    } else {
        serde_json::from_slice(&header_bytes)
            .map_err(|e| FrameError::Protocol(format!("invalid JSON frame header: {e}")))?
    };

    let mut payload = vec![0u8; payload_len];
    if payload_len > 0 {
        reader.read_exact(&mut payload).await.map_err(|e| {
            if e.kind() == io::ErrorKind::UnexpectedEof {
                FrameError::Eof
            } else {
                FrameError::Io(e)
            }
        })?;
    }

    Ok(Some(HybridFrame {
        frame_type,
        flags,
        stream_id,
        header,
        payload,
    }))
}

/// Priority frame queue preventing Head-of-Line blocking on multiplexed connections/pipes:
/// control frames always dequeue ahead of bulk binary data chunks.
pub struct PriorityFrameQueue {
    queues: tokio::sync::Mutex<(VecDeque<HybridFrame>, VecDeque<HybridFrame>)>,
    notify: Notify,
    in_flight: Arc<Semaphore>,
}

impl Default for PriorityFrameQueue {
    fn default() -> Self {
        Self::new(MAX_INFLIGHT_RPCS)
    }
}

impl PriorityFrameQueue {
    pub fn new(max_inflight: usize) -> Self {
        Self {
            queues: tokio::sync::Mutex::new((VecDeque::new(), VecDeque::new())),
            notify: Notify::new(),
            in_flight: Arc::new(Semaphore::new(max_inflight)),
        }
    }

    pub async fn acquire_inflight(&self) -> Result<OwnedSemaphorePermit, FrameError> {
        Arc::clone(&self.in_flight)
            .acquire_owned()
            .await
            .map_err(|_| FrameError::Protocol("in-flight semaphore closed".to_owned()))
    }

    pub fn available_inflight(&self) -> usize {
        self.in_flight.available_permits()
    }

    pub async fn enqueue(&self, frame: HybridFrame) {
        {
            let mut guard = self.queues.lock().await;
            if frame.is_priority() {
                guard.0.push_back(frame);
            } else {
                guard.1.push_back(frame);
            }
        }
        self.notify.notify_one();
    }

    pub async fn dequeue(&self) -> HybridFrame {
        loop {
            let notified = self.notify.notified();
            {
                let mut guard = self.queues.lock().await;
                if let Some(prio) = guard.0.pop_front() {
                    return prio;
                }
                if let Some(bulk) = guard.1.pop_front() {
                    return bulk;
                }
            }
            notified.await;
        }
    }
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    #[tokio::test]
    async fn binary_hybrid_frame_transfers_4mib_raw_payload_and_prioritizes_control() {
        let (mut client, mut server) = tokio::io::duplex(5 * 1024 * 1024);

        // Queue 3 bulk 256 KiB data frames, then enqueue 1 urgent control frame:
        // control frame must dequeue before all queued bulk data frames.
        let queue = PriorityFrameQueue::new(MAX_INFLIGHT_RPCS);
        for chunk_idx in 0..3u32 {
            queue
                .enqueue(HybridFrame::data(
                    7,
                    json!({"op": "file.read_stream", "seq": chunk_idx}),
                    vec![chunk_idx as u8; DEFAULT_FILE_CHUNK_BYTES],
                    chunk_idx == 2,
                ))
                .await;
        }
        queue
            .enqueue(HybridFrame::control(
                99,
                json!({"kind": "req", "method": "dag.get_heads"}),
                true,
            ))
            .await;

        let first = queue.dequeue().await;
        assert_eq!(first.stream_id, 99);
        assert_eq!(first.frame_type, FrameType::Control);

        // Verify 4 MiB maximum binary payload round-trips over async pipe without Base64.
        let mut raw_4mib = vec![0u8; MAX_PAYLOAD_BYTES];
        raw_4mib[0] = 0xaa;
        raw_4mib[MAX_PAYLOAD_BYTES - 1] = 0x55;
        let big_frame = HybridFrame::data(42, json!({"chunk": 0}), raw_4mib, true);

        let writer = tokio::spawn(async move {
            write_frame(&mut client, &big_frame)
                .await
                .expect("write 4 MiB frame");
        });
        let received = read_frame(&mut server)
            .await
            .expect("read 4 MiB frame")
            .expect("some frame");
        writer.await.expect("writer join");
        assert_eq!(received.stream_id, 42);
        assert_eq!(received.payload.len(), MAX_PAYLOAD_BYTES);
        assert_eq!(received.payload[0], 0xaa);
        assert_eq!(received.payload[MAX_PAYLOAD_BYTES - 1], 0x55);
        assert!(received.is_fin());

        // Oversized (> 4 MiB) payload rejected before wire write.
        let too_big = HybridFrame::data(1, json!({}), vec![0u8; MAX_PAYLOAD_BYTES + 1], true);
        assert!(matches!(
            too_big.encode(),
            Err(FrameError::PayloadTooLarge(_))
        ));

        // Backpressure limit = 16 in-flight permits.
        let mut permits = Vec::new();
        for _ in 0..MAX_INFLIGHT_RPCS {
            permits.push(queue.acquire_inflight().await.expect("permit"));
        }
        assert_eq!(queue.available_inflight(), 0);
        drop(permits);
        assert_eq!(queue.available_inflight(), MAX_INFLIGHT_RPCS);
    }
}
