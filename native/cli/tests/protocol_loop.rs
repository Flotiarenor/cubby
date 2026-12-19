//! 真实二进制上的协议循环验收：握手、能力表、解析 / 封面 / 抽帧错误码、并发、取消、
//! 非法行、超长行、超长响应改写、`shutdown` 退出 0 与 EOF 退出 0。

use std::collections::HashMap;
use std::io::{BufRead, BufReader, Write};
use std::path::PathBuf;
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::mpsc::{self, Receiver};
use std::thread;
use std::time::{Duration, Instant};

use cubby_kernel_core::{PROTOCOL_MAJOR, PROTOCOL_MINOR, VERSION};
use serde_json::{Value, json};

const RECV_TIMEOUT: Duration = Duration::from_secs(10);

struct Kernel {
    child: Child,
    stdin: Option<ChildStdin>,
    lines: Receiver<String>,
}

impl Kernel {
    fn spawn() -> Self {
        let mut child = Command::new(env!("CARGO_BIN_EXE_cubby-kernel"))
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .current_dir(std::env::temp_dir())
            .spawn()
            .expect("spawn cubby-kernel");
        let stdin = child.stdin.take().expect("stdin pipe");
        let stdout = child.stdout.take().expect("stdout pipe");
        let (tx, rx) = mpsc::channel::<String>();
        thread::spawn(move || {
            let mut reader = BufReader::new(stdout);
            let mut line = String::new();
            loop {
                line.clear();
                match reader.read_line(&mut line) {
                    Ok(0) => break,
                    Ok(_) => {
                        if tx
                            .send(line.trim_end_matches(['\r', '\n']).to_string())
                            .is_err()
                        {
                            break;
                        }
                    }
                    Err(_) => break,
                }
            }
        });
        Self {
            child,
            stdin: Some(stdin),
            lines: rx,
        }
    }

    fn send_raw(&mut self, text: &str) {
        let stdin = self.stdin.as_mut().expect("stdin still open");
        stdin.write_all(text.as_bytes()).expect("write request");
        stdin.write_all(b"\n").expect("write newline");
        stdin.flush().expect("flush request");
    }

    fn send(&mut self, value: &Value) {
        self.send_raw(&value.to_string());
    }

    fn next_line(&self) -> String {
        self.lines
            .recv_timeout(RECV_TIMEOUT)
            .expect("kernel response line")
    }

    fn next_json(&self) -> Value {
        let line = self.next_line();
        serde_json::from_str(&line)
            .unwrap_or_else(|error| panic!("invalid JSON line {line:?}: {error}"))
    }

    fn take_hello(&self) -> Value {
        let hello = self.next_json();
        assert_eq!(hello["event"], "hello");
        hello
    }

    /// 收齐一组 id 的响应（允许乱序）；收到清单之外的 id 视为失败。
    fn collect(&self, ids: &[u64]) -> HashMap<u64, Value> {
        let mut out = HashMap::new();
        while out.len() < ids.len() {
            let value = self.next_json();
            let id = value["id"].as_u64().unwrap_or(0);
            assert!(
                ids.contains(&id),
                "unexpected response for id {id}: {value}"
            );
            out.insert(id, value);
        }
        out
    }

    fn shutdown(&mut self, id: u64) -> i32 {
        self.send(&json!({"id": id, "method": "shutdown", "params": {}}));
        let response = self.next_json();
        assert_eq!(response["id"], id);
        assert_eq!(response["ok"], true);
        assert_eq!(response["result"], json!({}));
        self.wait_exit(RECV_TIMEOUT)
            .expect("kernel exits after shutdown")
    }

    fn wait_exit(&mut self, timeout: Duration) -> Option<i32> {
        let deadline = Instant::now() + timeout;
        loop {
            if let Some(status) = self.child.try_wait().expect("try_wait") {
                return status.code();
            }
            if Instant::now() >= deadline {
                return None;
            }
            thread::sleep(Duration::from_millis(20));
        }
    }
}

impl Drop for Kernel {
    fn drop(&mut self) {
        self.stdin.take();
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

fn temp_path(name: &str) -> PathBuf {
    let mut path = std::env::temp_dir();
    path.push(format!("cubby-kernel-it-{}-{name}", std::process::id()));
    path
}

fn write_temp(name: &str, bytes: &[u8]) -> PathBuf {
    let path = temp_path(name);
    std::fs::write(&path, bytes).expect("write temp sample");
    path
}

fn remove(path: &PathBuf) {
    let _ = std::fs::remove_file(path);
}

fn minimal_wav() -> Vec<u8> {
    let mut fmt = Vec::new();
    fmt.extend_from_slice(&1u16.to_le_bytes());
    fmt.extend_from_slice(&1u16.to_le_bytes());
    fmt.extend_from_slice(&8000u32.to_le_bytes());
    fmt.extend_from_slice(&16000u32.to_le_bytes());
    fmt.extend_from_slice(&2u16.to_le_bytes());
    fmt.extend_from_slice(&16u16.to_le_bytes());
    let mut body = b"WAVE".to_vec();
    body.extend_from_slice(b"fmt ");
    body.extend_from_slice(&(fmt.len() as u32).to_le_bytes());
    body.extend_from_slice(&fmt);
    body.extend_from_slice(b"data");
    body.extend_from_slice(&1600u32.to_le_bytes());
    body.extend_from_slice(&[0u8; 1600]);
    let mut out = b"RIFF".to_vec();
    out.extend_from_slice(&((body.len() + 4) as u32).to_le_bytes());
    out.extend_from_slice(&body);
    out
}

fn minimal_mp3_with_cover() -> Vec<u8> {
    let jpeg = [0xFF, 0xD8, 0xFF, 0xE0, 1, 2, 3, 4];
    let mut payload = vec![
        0u8, b'i', b'm', b'a', b'g', b'e', b'/', b'j', b'p', b'e', b'g', 0, 3, 0,
    ];
    payload.extend_from_slice(&jpeg);
    let mut frame = b"APIC".to_vec();
    frame.extend_from_slice(&(payload.len() as u32).to_be_bytes());
    frame.extend_from_slice(&[0, 0]);
    frame.extend_from_slice(&payload);
    let size = frame.len() as u32;
    let mut out = vec![b'I', b'D', b'3', 3, 0, 0];
    out.extend_from_slice(&[
        ((size >> 21) & 0x7F) as u8,
        ((size >> 14) & 0x7F) as u8,
        ((size >> 7) & 0x7F) as u8,
        (size & 0x7F) as u8,
    ]);
    out.extend_from_slice(&frame);
    for _ in 0..2 {
        let mut mpeg = vec![0u8; 417];
        mpeg[..4].copy_from_slice(&[0xFF, 0xFB, 0x90, 0x00]);
        out.extend_from_slice(&mpeg);
    }
    out
}

fn base64_decode(text: &str) -> Vec<u8> {
    // 只用于测试里已知的短负载；用 base64 crate 太重，这里调用 core 依赖的同一实现。
    use base64::Engine as _;
    base64::engine::general_purpose::STANDARD
        .decode(text)
        .expect("valid base64")
}

#[test]
fn version_flag_matches_the_frozen_format() {
    let output = Command::new(env!("CARGO_BIN_EXE_cubby-kernel"))
        .arg("--version")
        .output()
        .expect("run --version");
    assert!(output.status.success());
    let text = String::from_utf8(output.stdout).expect("utf8 version output");
    assert_eq!(text.trim_end(), format!("{VERSION} (protocol 1.2)"));

    let output = Command::new(env!("CARGO_BIN_EXE_cubby-kernel"))
        .arg("--unknown")
        .output()
        .expect("run with bad arg");
    assert_eq!(output.status.code(), Some(2));
}

#[test]
fn image_thumbnail_supports_the_rectangular_box_on_the_wire() {
    // 8x6 的合成 PNG：放进 4x2 包围盒按 Pillow 取整得到 3x2。
    let png = base64_decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAgAAAAGCAIAAABxZ0isAAAAFElEQVR4nGM8YSPHgA0wYRWlkwQArGwBLnr398IAAAAASUVORK5CYII=",
    );
    let path = write_temp("image-box.png", &png);
    let path_text = path.to_string_lossy().into_owned();
    let mut kernel = Kernel::spawn();
    let _ = kernel.take_hello();
    kernel.send(&json!({
        "id": 1,
        "method": "image_thumbnail",
        "params": {"path": path_text, "max_width": 4, "max_height": 2, "quality": 85}
    }));
    let response = kernel.next_json();
    assert_eq!(response["id"], 1);
    assert_eq!(response["ok"], true, "unexpected error: {response}");
    let result = &response["result"];
    assert_eq!(result["mime"], "image/png");
    assert_eq!(result["width"], 3);
    assert_eq!(result["height"], 2);
    let data = base64_decode(result["data_b64"].as_str().unwrap());
    assert_eq!(&data[..8], b"\x89PNG\r\n\x1a\n");

    // 缺一个边、0 值等参数错误在协议层拒绝。
    for (index, params) in [
        json!({"path": &path_text, "max_width": 4}),
        json!({"path": &path_text, "max_height": 2}),
        json!({"path": &path_text, "max_width": 0, "max_height": 2}),
        json!({"path": &path_text, "max_width": 4, "max_height": 4097}),
    ]
    .into_iter()
    .enumerate()
    {
        let id = index + 2;
        kernel.send(&json!({"id": id, "method": "image_thumbnail", "params": params}));
        let response = kernel.next_json();
        assert_eq!(response["id"], id);
        assert_eq!(response["ok"], false);
        assert_eq!(response["error"]["code"], "bad_request");
    }
    assert_eq!(kernel.shutdown(100), 0);
    remove(&path);
}

#[test]
fn hello_capabilities_and_shutdown() {
    let mut kernel = Kernel::spawn();
    let hello = kernel.take_hello();
    assert_eq!(hello["protocol"], PROTOCOL_MAJOR);
    assert_eq!(hello["protocol_minor"], PROTOCOL_MINOR);
    assert_eq!(hello["version"], VERSION);
    #[cfg(all(target_os = "windows", target_arch = "x86_64"))]
    assert_eq!(hello["platform"], "windows-x86_64");
    #[cfg(all(target_os = "linux", target_arch = "x86_64"))]
    assert_eq!(hello["platform"], "linux-x86_64");
    let methods = hello["methods"].as_array().expect("methods array");
    assert_eq!(methods.len(), 8);
    for method in [
        "capabilities",
        "parse_audio",
        "probe_video",
        "extract_cover",
        "extract_frame",
        "image_thumbnail",
        "cancel",
        "shutdown",
    ] {
        assert!(
            methods.iter().any(|item| item == method),
            "missing method {method}"
        );
    }
    assert!(!methods.iter().any(|item| item == "hello"));
    let features = hello["features"].as_array().unwrap();
    assert!(features.iter().any(|item| item == "base64_payload_v1"));
    assert!(features.iter().any(|item| item == "cancel_v1"));
    assert_eq!(
        hello["capabilities"]["parsers"]["audio"]
            .as_array()
            .unwrap()
            .len(),
        10
    );
    assert_eq!(
        hello["capabilities"]["parsers"]["video"]
            .as_array()
            .unwrap()
            .len(),
        7
    );
    assert_eq!(
        hello["capabilities"]["parsers"]["embedded_cover"]
            .as_array()
            .unwrap()
            .len(),
        5
    );
    let audio_exts: Vec<&str> = hello["capabilities"]["parsers"]["audio"]
        .as_array()
        .unwrap()
        .iter()
        .filter_map(|entry| entry["ext"].as_str())
        .collect();
    for ext in [
        ".wav", ".mp3", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".wma", ".ape", ".wv",
    ] {
        assert!(audio_exts.contains(&ext), "missing audio ext {ext}");
    }
    let video_exts: Vec<&str> = hello["capabilities"]["parsers"]["video"]
        .as_array()
        .unwrap()
        .iter()
        .filter_map(|entry| entry["ext"].as_str())
        .collect();
    for ext in [".mp4", ".mkv", ".webm", ".avi", ".mov", ".flv", ".wmv"] {
        assert!(video_exts.contains(&ext), "missing video ext {ext}");
    }
    // 平台解码器在运行期探测：Windows 上可能列出 media_foundation / shell_thumbnail，
    // Linux 上可能列出 gstreamer，其它平台为空。这里只校验契约形状（名字在已知集合内、
    // 容器非空；FLV 在 Windows 解码器上是已知缺口，Linux 的 GStreamer 由 flvdemux 决定）。
    let decoders = hello["capabilities"]["decoders"]["video_frame"]
        .as_array()
        .expect("decoders.video_frame 应为数组");
    for entry in decoders {
        let name = entry["name"].as_str().expect("decoder name");
        assert!(
            matches!(name, "media_foundation" | "shell_thumbnail" | "gstreamer"),
            "unexpected decoder {name}"
        );
        let containers = entry["containers"].as_array().expect("containers");
        assert!(
            !containers.is_empty(),
            "decoder {name} must declare containers"
        );
        if name != "gstreamer" {
            assert!(
                !containers.iter().any(|container| container == ".flv"),
                "FLV 是 Windows 解码器能力表声明的已知缺口"
            );
        }
    }

    kernel.send(&json!({"id": 1, "method": "capabilities", "params": {}}));
    let response = kernel.next_json();
    assert_eq!(response["id"], 1);
    assert_eq!(response["ok"], true);
    let result = response["result"].clone();
    let mut expected = hello.clone();
    expected.as_object_mut().unwrap().remove("event");
    assert_eq!(result, expected);

    assert_eq!(kernel.shutdown(2), 0);
}

#[test]
fn parse_cover_and_error_codes_over_the_wire() {
    let wav = write_temp("wire.wav", &minimal_wav());
    let mp3 = write_temp("wire.mp3", &minimal_mp3_with_cover());
    let dir_mp3 = temp_path("dir.mp3");
    std::fs::create_dir_all(&dir_mp3).expect("create dir sample");
    let missing = temp_path("missing.mp3");

    let mut kernel = Kernel::spawn();
    let _ = kernel.take_hello();
    let wav_path = wav.to_string_lossy().into_owned();
    let mp3_path = mp3.to_string_lossy().into_owned();
    kernel.send(&json!({"id": 1, "method": "parse_audio", "params": {"path": wav_path}}));
    let response = kernel.next_json();
    assert_eq!(response["ok"], true);
    assert_eq!(response["result"]["format"], "wav");
    assert_eq!(response["result"]["duration"], 0.1);
    assert_eq!(response["result"]["has_cover"], false);
    assert_eq!(response["result"]["title"], Value::Null);

    kernel.send(&json!({"id": 2, "method": "parse_audio", "params": {"path": mp3_path}}));
    let response = kernel.next_json();
    assert_eq!(response["ok"], true);
    assert_eq!(response["result"]["format"], "mp3");
    assert_eq!(response["result"]["has_cover"], true);
    assert!(
        response["result"]["duration"]
            .as_f64()
            .is_some_and(|value| value > 0.0)
    );

    kernel.send(&json!({"id": 3, "method": "extract_cover", "params": {"path": mp3_path}}));
    let response = kernel.next_json();
    assert_eq!(response["ok"], true);
    assert_eq!(response["result"]["mime"], "image/jpeg");
    let cover = base64_decode(response["result"]["data_b64"].as_str().unwrap());
    assert_eq!(cover, vec![0xFF, 0xD8, 0xFF, 0xE0, 1, 2, 3, 4]);

    kernel.send(&json!({"id": 4, "method": "extract_cover", "params": {"path": wav_path}}));
    let response = kernel.next_json();
    assert_eq!(response["ok"], false);
    assert_eq!(response["error"]["code"], "unsupported_format");
    assert!(response["error"]["detail"].is_object());

    kernel.send(
        &json!({"id": 5, "method": "extract_frame", "params": {"path": mp3_path, "seeks": [1.0]}}),
    );
    let response = kernel.next_json();
    assert_eq!(response["ok"], false);
    assert_eq!(response["error"]["code"], "decoder_unavailable");

    kernel.send(&json!({"id": 6, "method": "probe_video", "params": {"path": wav_path}}));
    let response = kernel.next_json();
    assert_eq!(response["ok"], false);
    assert_eq!(response["error"]["code"], "unsupported_format");

    kernel.send(&json!({"id": 7, "method": "parse_audio", "params": {"path": "relative.mp3"}}));
    let response = kernel.next_json();
    assert_eq!(response["ok"], false);
    assert_eq!(response["error"]["code"], "bad_request");

    let missing_path = missing.to_string_lossy().into_owned();
    kernel.send(&json!({"id": 8, "method": "parse_audio", "params": {"path": missing_path}}));
    let response = kernel.next_json();
    assert_eq!(response["ok"], false);
    assert_eq!(response["error"]["code"], "not_found");

    let dir_path = dir_mp3.to_string_lossy().into_owned();
    kernel.send(&json!({"id": 9, "method": "parse_audio", "params": {"path": dir_path}}));
    let response = kernel.next_json();
    assert_eq!(response["ok"], false);
    assert_eq!(response["error"]["code"], "not_a_file");

    kernel.send(&json!({"id": 10, "method": "no_such_method", "params": {}}));
    let response = kernel.next_json();
    assert_eq!(response["ok"], false);
    assert_eq!(response["error"]["code"], "unknown_method");

    kernel.send(&json!({"id": 11, "method": "parse_audio", "params": {"path": 5}}));
    let response = kernel.next_json();
    assert_eq!(response["ok"], false);
    assert_eq!(response["error"]["code"], "bad_request");

    assert_eq!(kernel.shutdown(12), 0);
    remove(&wav);
    remove(&mp3);
    let _ = std::fs::remove_dir_all(&dir_mp3);
}

#[test]
fn concurrent_requests_cancel_and_malformed_lines_keep_the_loop_alive() {
    let wav = write_temp("loop.wav", &minimal_wav());
    let mp3 = write_temp("loop.mp3", &minimal_mp3_with_cover());
    let wav_path = wav.to_string_lossy().into_owned();
    let mp3_path = mp3.to_string_lossy().into_owned();

    let mut kernel = Kernel::spawn();
    let _ = kernel.take_hello();

    // 并发：抽帧请求（立即 decoder_unavailable）与两个解析请求同时发出，响应可乱序。
    kernel.send(
        &json!({"id": 10, "method": "extract_frame", "params": {"path": mp3_path, "seeks": [1.0]}}),
    );
    kernel.send(&json!({"id": 11, "method": "parse_audio", "params": {"path": mp3_path}}));
    kernel.send(&json!({"id": 12, "method": "parse_audio", "params": {"path": wav_path}}));
    let responses = kernel.collect(&[10, 11, 12]);
    assert_eq!(responses[&10]["error"]["code"], "decoder_unavailable");
    assert_eq!(responses[&11]["ok"], true);
    assert_eq!(responses[&12]["ok"], true);

    // 取消：发一个解析请求后立刻 cancel 它；目标要么成功要么 cancelled，cancel 自身必须成功。
    kernel.send(&json!({"id": 20, "method": "parse_audio", "params": {"path": mp3_path}}));
    kernel.send(&json!({"id": 21, "method": "cancel", "params": {"id": 20}}));
    let responses = kernel.collect(&[20, 21]);
    assert_eq!(responses[&21]["ok"], true);
    assert_eq!(responses[&21]["result"], json!({}));
    let target = &responses[&20];
    if target["ok"] == true {
        assert_eq!(target["result"]["format"], "mp3");
    } else {
        assert_eq!(target["error"]["code"], "cancelled");
    }

    // 取消不存在的 id 与非法 cancel 参数。
    kernel.send(&json!({"id": 22, "method": "cancel", "params": {"id": 999999}}));
    kernel.send(&json!({"id": 23, "method": "cancel", "params": {}}));
    let responses = kernel.collect(&[22, 23]);
    assert_eq!(responses[&22]["ok"], true);
    assert_eq!(responses[&23]["ok"], false);
    assert_eq!(responses[&23]["error"]["code"], "bad_request");

    // 非法行（非 JSON、缺 id）被丢弃，循环继续处理后续请求。
    kernel.send_raw("this is not json");
    kernel.send_raw(r#"{"id": 0, "method": "capabilities"}"#);
    kernel.send_raw("");
    kernel.send(&json!({"id": 30, "method": "capabilities", "params": {}}));
    let response = kernel.next_json();
    assert_eq!(response["id"], 30);
    assert_eq!(response["ok"], true);

    // 超长请求行（> 1 MiB）：前缀里的 id 得到 too_large 响应，随后请求仍可处理。
    let huge = "x".repeat(1024 * 1024 + 16);
    let over = json!({"id": 31, "method": "parse_audio", "params": {"path": huge}});
    kernel.send(&over);
    let response = kernel.next_json();
    assert_eq!(response["id"], 31);
    assert_eq!(response["ok"], false);
    assert_eq!(response["error"]["code"], "too_large");
    kernel.send(&json!({"id": 32, "method": "capabilities", "params": {}}));
    let response = kernel.next_json();
    assert_eq!(response["id"], 32);
    assert_eq!(response["ok"], true);

    assert_eq!(kernel.shutdown(33), 0);
    remove(&wav);
    remove(&mp3);
}

#[test]
fn eof_cancels_and_exits_zero() {
    let mut kernel = Kernel::spawn();
    let _ = kernel.take_hello();
    // 关闭 stdin：内核应取消在途请求、有界收尾并以 0 退出。
    kernel.stdin.take();
    let status = kernel.wait_exit(RECV_TIMEOUT);
    assert_eq!(status, Some(0), "kernel must exit 0 on stdin EOF");
}

#[test]
fn shutdown_exit_status_is_zero_and_stdout_only_carries_protocol_lines() {
    let mut kernel = Kernel::spawn();
    let hello = kernel.take_hello();
    assert!(hello.is_object());
    assert_eq!(kernel.shutdown(1), 0);
    // 除 hello 与 shutdown 响应外，不应再有额外行（日志只写 stderr）。
    assert!(kernel.lines.try_recv().is_err());
}
