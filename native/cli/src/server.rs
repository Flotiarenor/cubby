//! 协议循环：stdin 行读取（带字节上限）、请求并发分池、`cancel` 即时处理、单写者
//! stdout、`shutdown` 应答后退出 0、EOF 有界收尾。
//!
//! 线程模型：
//! - `stdin-reader` 线程独立读 stdin 并按行上限切分，行长超限时丢弃该行剩余部分；
//!   它只管读，因此 worker 阻塞在解码上时 EOF 仍能被观察到。
//! - 分发线程（主线程）处理事件：`cancel` 立即查在途表并点亮目标取消标志；`shutdown`
//!   先写应答再取消在途请求；其余请求登记到在途表后投入对应池。
//! - 短请求池（`SHORT_POOL_WORKERS`）执行 `capabilities`/`parse_audio`/`probe_video`/
//!   `extract_cover`；抽帧池（`FRAME_POOL_WORKERS`）执行 `extract_frame`；图像缩略图池
//!   （`IMAGE_POOL_WORKERS` 为上限，运行时不超过可用并行度）单独执行 `image_thumbnail`，
//!   避免缩略图把抽帧请求堵在队列里，也不把高核开发机的 worker 数外推到低核设备。
//! - 响应由 worker 直接写 stdout（互斥锁保证一次只写一行并 flush）；写出前过
//!   `encode_response_line`，超过单行上限改写为 `too_large`。

use std::collections::HashMap;
use std::io::{self, BufRead, BufReader, Stdout, Write};
use std::sync::mpsc::{self, Receiver, Sender};
use std::sync::{Arc, Condvar, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use cubby_kernel_core::decoder::DecoderRegistry;
use cubby_kernel_core::limits::{
    FRAME_POOL_WORKERS, IMAGE_POOL_WORKERS, MAX_CONTROL_LINE_BYTES, SHORT_POOL_WORKERS,
};
use cubby_kernel_core::protocol::best_effort_id;
use cubby_kernel_core::{
    CancelToken, KernelError, Request, Response, capabilities, encode_response_line,
    handle_request, parse_request_line,
};
use serde_json::{Map, Value};

/// stdin 到达 EOF 后等待在途请求收尾的时间上限。
const EOF_DRAIN_TIMEOUT: Duration = Duration::from_secs(2);

/// `shutdown` 应答后等待在途请求收尾的时间上限（它们已被取消）。
const SHUTDOWN_DRAIN_TIMEOUT: Duration = Duration::from_millis(500);

/// 进程入口的协议循环；返回退出码。
pub fn run() -> i32 {
    // 平台环境准备必须在创建线程与任何 GStreamer 调用之前：Linux 上把 GStreamer 的
    // registry 指向临时目录并关闭更新；Windows 与其它平台为空操作。
    cubby_kernel_core::decoder::prepare_platform_environment();
    // 平台解码器按运行期探测注册：Windows 上是 Media Foundation 与 Shell 缩略图，
    // Linux 上是运行时动态加载的 GStreamer，其它平台为空。
    let registry = Arc::new(DecoderRegistry::platform());
    let output = Arc::new(Output::new(io::stdout()));
    let state = Arc::new(InFlight::new());

    let hello = capabilities::hello_payload(&registry).to_string();
    if let Err(error) = output.write_line(&hello) {
        eprintln!("[cubby-kernel] failed to write hello: {error}");
        return 0;
    }

    let (event_tx, event_rx) = mpsc::channel::<ReaderEvent>();
    let (short_tx, short_rx) = mpsc::channel::<Job>();
    let (frame_tx, frame_rx) = mpsc::channel::<Job>();
    let (image_tx, image_rx) = mpsc::channel::<Job>();

    let mut threads = Vec::new();
    match spawn_reader(event_tx) {
        Ok(handle) => threads.push(handle),
        Err(error) => {
            eprintln!("[cubby-kernel] failed to start stdin reader: {error}");
            return 1;
        }
    }
    match spawn_pool(
        "short",
        SHORT_POOL_WORKERS,
        short_rx,
        &registry,
        &state,
        &output,
    ) {
        Ok(handles) => threads.extend(handles),
        Err(error) => {
            eprintln!("[cubby-kernel] failed to start short pool: {error}");
            return 1;
        }
    }
    match spawn_pool(
        "frame",
        FRAME_POOL_WORKERS,
        frame_rx,
        &registry,
        &state,
        &output,
    ) {
        Ok(handles) => threads.extend(handles),
        Err(error) => {
            eprintln!("[cubby-kernel] failed to start frame pool: {error}");
            return 1;
        }
    }
    let available_parallelism = thread::available_parallelism()
        .map(|count| count.get())
        .unwrap_or(1);
    match spawn_pool(
        "image",
        image_pool_worker_count(available_parallelism),
        image_rx,
        &registry,
        &state,
        &output,
    ) {
        Ok(handles) => threads.extend(handles),
        Err(error) => {
            eprintln!("[cubby-kernel] failed to start image pool: {error}");
            return 1;
        }
    }

    let dispatcher = Dispatcher {
        output,
        state,
        short: short_tx,
        frame: frame_tx,
        image: image_tx,
    };
    let code = dispatcher.run(&event_rx);
    // 分发线程结束时投递通道随 dispatcher 关闭；worker 在收尾后退出。进程退出由
    // main 的 process::exit 完成，阻塞在不可中断解码里的 worker 不会拖住退出。
    drop(threads);
    code
}

struct Output {
    inner: Mutex<Stdout>,
}

impl Output {
    fn new(stdout: Stdout) -> Self {
        Self {
            inner: Mutex::new(stdout),
        }
    }

    /// 单写者：整行（含换行）在锁内写出并 flush；超长改写在调用方完成。
    fn write_line(&self, line: &str) -> io::Result<()> {
        let mut out = self
            .inner
            .lock()
            .map_err(|_| io::Error::other("stdout lock poisoned"))?;
        out.write_all(line.as_bytes())?;
        out.write_all(b"\n")?;
        out.flush()
    }
}

struct InFlight {
    inner: Mutex<HashMap<u64, CancelToken>>,
    emptied: Condvar,
}

impl InFlight {
    fn new() -> Self {
        Self {
            inner: Mutex::new(HashMap::new()),
            emptied: Condvar::new(),
        }
    }

    fn lock(&self) -> std::sync::MutexGuard<'_, HashMap<u64, CancelToken>> {
        self.inner
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
    }

    /// 登记在途请求；同一 id 已存在时拒绝（不覆盖，避免两条响应共用一个 id）。
    fn register(&self, id: u64, token: CancelToken) -> bool {
        let mut map = self.lock();
        if map.contains_key(&id) {
            return false;
        }
        map.insert(id, token);
        true
    }

    /// 响应写出后移除在途记录。
    fn finish(&self, id: u64) {
        let mut map = self.lock();
        map.remove(&id);
        if map.is_empty() {
            self.emptied.notify_all();
        }
    }

    /// 按 id 取消在途请求；目标已完成或 id 不存在时返回 `false`（`cancel` 仍应答成功）。
    fn cancel(&self, id: u64) -> bool {
        let map = self.lock();
        match map.get(&id) {
            Some(token) => {
                token.cancel();
                true
            }
            None => false,
        }
    }

    fn cancel_all(&self) {
        let map = self.lock();
        for token in map.values() {
            token.cancel();
        }
    }

    /// 等待在途请求归零，最多等 `timeout`。
    fn drain_bounded(&self, timeout: Duration) {
        let deadline = Instant::now() + timeout;
        let mut map = self.lock();
        while !map.is_empty() {
            let remaining = deadline.saturating_duration_since(Instant::now());
            if remaining.is_zero() {
                break;
            }
            let (guard, result) = match self.emptied.wait_timeout(map, remaining) {
                Ok(pair) => pair,
                Err(poisoned) => poisoned.into_inner(),
            };
            map = guard;
            if result.timed_out() {
                break;
            }
        }
    }
}

struct Job {
    request: Request,
    cancel: CancelToken,
}

struct Dispatcher {
    output: Arc<Output>,
    state: Arc<InFlight>,
    short: Sender<Job>,
    frame: Sender<Job>,
    image: Sender<Job>,
}

/// 业务方法对应的 worker 池。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum PoolKind {
    Short,
    Frame,
    Image,
}

impl PoolKind {
    fn for_method(method: &str) -> Self {
        match method {
            "extract_frame" => Self::Frame,
            "image_thumbnail" => Self::Image,
            _ => Self::Short,
        }
    }
}

impl Dispatcher {
    fn run(&self, events: &Receiver<ReaderEvent>) -> i32 {
        loop {
            match events.recv() {
                Ok(ReaderEvent::Line { data, over_limit }) => {
                    if over_limit {
                        self.reject_over_limit(&data);
                        continue;
                    }
                    if let Some(code) = self.handle_line(&data) {
                        return code;
                    }
                }
                Ok(ReaderEvent::Eof) => {
                    self.state.cancel_all();
                    self.state.drain_bounded(EOF_DRAIN_TIMEOUT);
                    return 0;
                }
                Ok(ReaderEvent::Error(message)) => {
                    eprintln!("[cubby-kernel] stdin read error: {message}");
                    self.state.cancel_all();
                    self.state.drain_bounded(EOF_DRAIN_TIMEOUT);
                    return 0;
                }
                Err(_) => {
                    self.state.cancel_all();
                    self.state.drain_bounded(EOF_DRAIN_TIMEOUT);
                    return 0;
                }
            }
        }
    }

    /// 超长请求行：只保留前缀里能识别出的 id，回 `too_large`；找不到 id 就只记日志。
    fn reject_over_limit(&self, prefix: &[u8]) {
        let text = String::from_utf8_lossy(prefix);
        match best_effort_id(&text) {
            Some(id) => self.write_error(
                id,
                KernelError::too_large("request line exceeds the 1 MiB control line limit"),
            ),
            None => {
                eprintln!("[cubby-kernel] dropped an over-limit request line without a readable id")
            }
        }
    }

    /// 处理一行请求；返回 `Some(exit_code)` 表示分发线程应退出（`shutdown`）。
    fn handle_line(&self, data: &[u8]) -> Option<i32> {
        let text = match std::str::from_utf8(data) {
            Ok(text) => text,
            Err(error) => {
                let prefix = String::from_utf8_lossy(&data[..error.valid_up_to()]);
                match best_effort_id(&prefix) {
                    Some(id) => self.write_error(
                        id,
                        KernelError::bad_request("request line is not valid UTF-8"),
                    ),
                    None => eprintln!(
                        "[cubby-kernel] dropped a non-UTF-8 request line ({} bytes)",
                        data.len()
                    ),
                }
                return None;
            }
        };
        if text.trim().is_empty() {
            return None;
        }
        let request = match parse_request_line(text) {
            Ok(request) => request,
            Err(failure) => {
                match failure.id {
                    Some(id) => self.write_error(id, failure.error),
                    None => eprintln!(
                        "[cubby-kernel] dropped an invalid request line: {}",
                        failure.error.message
                    ),
                }
                return None;
            }
        };
        match request.method.as_str() {
            "cancel" => {
                self.handle_cancel(request);
                None
            }
            "shutdown" => {
                self.write_ok(request.id, Value::Object(Map::new()));
                self.state.cancel_all();
                self.state.drain_bounded(SHUTDOWN_DRAIN_TIMEOUT);
                Some(0)
            }
            _ => {
                self.dispatch(request);
                None
            }
        }
    }

    fn handle_cancel(&self, request: Request) {
        let target = request
            .params
            .get("id")
            .and_then(Value::as_u64)
            .filter(|id| *id > 0);
        match target {
            Some(target_id) => {
                self.state.cancel(target_id);
                // 目标已完成或 id 不存在时同样返回成功（目标已经结束，没有可取消的工作）。
                self.write_ok(request.id, Value::Object(Map::new()));
            }
            None => self.write_error(
                request.id,
                KernelError::bad_request("params.id must be a positive integer"),
            ),
        }
    }

    fn dispatch(&self, request: Request) {
        let id = request.id;
        let token = CancelToken::new();
        if !self.state.register(id, token.clone()) {
            eprintln!("[cubby-kernel] dropped duplicate in-flight request id {id}");
            return;
        }
        let sender = match PoolKind::for_method(&request.method) {
            PoolKind::Short => &self.short,
            PoolKind::Frame => &self.frame,
            PoolKind::Image => &self.image,
        };
        let job = Job {
            request,
            cancel: token,
        };
        if sender.send(job).is_err() {
            self.state.finish(id);
            self.write_error(id, KernelError::internal("worker pool is not available"));
        }
    }

    fn write_ok(&self, id: u64, result: Value) {
        let line = encode_response_line(&Response::ok(id, result));
        self.write_line_or_exit(&line);
    }

    fn write_error(&self, id: u64, error: KernelError) {
        let line = encode_response_line(&Response::error(id, error));
        self.write_line_or_exit(&line);
    }

    fn write_line_or_exit(&self, line: &str) {
        if let Err(error) = self.output.write_line(line) {
            eprintln!("[cubby-kernel] stdout write failed: {error}");
            self.state.cancel_all();
            self.state.drain_bounded(SHUTDOWN_DRAIN_TIMEOUT);
            std::process::exit(0);
        }
    }
}

enum ReaderEvent {
    Line { data: Vec<u8>, over_limit: bool },
    Eof,
    Error(String),
}

enum LineOutcome {
    Line { data: Vec<u8>, over_limit: bool },
    Eof,
}

fn spawn_reader(tx: Sender<ReaderEvent>) -> io::Result<thread::JoinHandle<()>> {
    thread::Builder::new()
        .name("stdin-reader".to_string())
        .spawn(move || {
            let stdin = io::stdin();
            let mut reader = BufReader::with_capacity(64 * 1024, stdin.lock());
            loop {
                match read_limited_line(&mut reader, MAX_CONTROL_LINE_BYTES) {
                    Ok(LineOutcome::Line { data, over_limit }) => {
                        if tx.send(ReaderEvent::Line { data, over_limit }).is_err() {
                            break;
                        }
                    }
                    Ok(LineOutcome::Eof) => {
                        let _ = tx.send(ReaderEvent::Eof);
                        break;
                    }
                    Err(error) => {
                        let _ = tx.send(ReaderEvent::Error(error.to_string()));
                        break;
                    }
                }
            }
        })
}

/// 读取一行，超过 `limit` 时只保留前 `limit` 字节并继续丢弃到换行（`over_limit=true`）。
fn read_limited_line<R: BufRead>(reader: &mut R, limit: usize) -> io::Result<LineOutcome> {
    let mut data: Vec<u8> = Vec::new();
    let mut over_limit = false;
    loop {
        let buffer = reader.fill_buf()?;
        if buffer.is_empty() {
            if data.is_empty() && !over_limit {
                return Ok(LineOutcome::Eof);
            }
            return Ok(LineOutcome::Line { data, over_limit });
        }
        if let Some(position) = buffer.iter().position(|&byte| byte == b'\n') {
            let chunk = &buffer[..position];
            if !over_limit {
                if data.len() + chunk.len() > limit {
                    let keep = limit.saturating_sub(data.len());
                    data.extend_from_slice(&chunk[..keep]);
                    over_limit = true;
                } else {
                    data.extend_from_slice(chunk);
                }
            }
            reader.consume(position + 1);
            return Ok(LineOutcome::Line { data, over_limit });
        }
        let consumed = buffer.len();
        if !over_limit {
            if data.len() + consumed > limit {
                let keep = limit.saturating_sub(data.len());
                data.extend_from_slice(&buffer[..keep]);
                over_limit = true;
            } else {
                data.extend_from_slice(buffer);
            }
        }
        reader.consume(consumed);
    }
}

fn spawn_pool(
    name: &str,
    workers: usize,
    receiver: Receiver<Job>,
    registry: &Arc<DecoderRegistry>,
    state: &Arc<InFlight>,
    output: &Arc<Output>,
) -> io::Result<Vec<thread::JoinHandle<()>>> {
    let shared = Arc::new(Mutex::new(receiver));
    let mut handles = Vec::with_capacity(workers);
    for index in 0..workers {
        let receiver = Arc::clone(&shared);
        let registry = Arc::clone(registry);
        let state = Arc::clone(state);
        let output = Arc::clone(output);
        let handle = thread::Builder::new()
            .name(format!("{name}-{index}"))
            .spawn(move || worker_loop(&receiver, &registry, &state, &output))?;
        handles.push(handle);
    }
    Ok(handles)
}

/// 图像缩略图池实际 worker 数：常量是上限，同时不超过可用并行度。
fn image_pool_worker_count(available_parallelism: usize) -> usize {
    IMAGE_POOL_WORKERS.min(available_parallelism.max(1))
}

fn worker_loop(
    receiver: &Mutex<Receiver<Job>>,
    registry: &DecoderRegistry,
    state: &InFlight,
    output: &Output,
) {
    loop {
        let job = {
            let guard = match receiver.lock() {
                Ok(guard) => guard,
                Err(poisoned) => poisoned.into_inner(),
            };
            match guard.recv() {
                Ok(job) => job,
                Err(_) => return,
            }
        };
        let id = job.request.id;
        let response = if job.cancel.is_cancelled() {
            Response::error(id, KernelError::cancelled())
        } else {
            let response = handle_request(&job.request, registry, &job.cancel);
            if job.cancel.is_cancelled() {
                Response::error(id, KernelError::cancelled())
            } else {
                response
            }
        };
        let line = encode_response_line(&response);
        if let Err(error) = output.write_line(&line) {
            eprintln!("[cubby-kernel] stdout write failed: {error}");
            state.cancel_all();
            std::process::exit(0);
        }
        state.finish(id);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Cursor;

    fn read_all(input: &[u8], limit: usize) -> Vec<(Vec<u8>, bool)> {
        let mut reader = BufReader::new(Cursor::new(input.to_vec()));
        let mut lines = Vec::new();
        while let LineOutcome::Line { data, over_limit } =
            read_limited_line(&mut reader, limit).unwrap()
        {
            lines.push((data, over_limit));
        }
        lines
    }

    #[test]
    fn reads_lines_under_the_limit_and_keeps_a_partial_last_line() {
        let lines = read_all(b"a\nbb\nccc", 16);
        assert_eq!(lines.len(), 3);
        assert_eq!(lines[0], (b"a".to_vec(), false));
        assert_eq!(lines[1], (b"bb".to_vec(), false));
        assert_eq!(lines[2], (b"ccc".to_vec(), false));
    }

    #[test]
    fn over_limit_line_keeps_the_prefix_and_drains_to_newline() {
        let lines = read_all(b"0123456789\nshort\n", 4);
        assert_eq!(lines.len(), 2);
        assert_eq!(lines[0], (b"0123".to_vec(), true));
        assert_eq!(lines[1], (b"shor".to_vec(), true));

        let lines = read_all(b"abcde\nok\n", 4);
        assert_eq!(lines.len(), 2);
        assert_eq!(lines[0], (b"abcd".to_vec(), true));
        assert_eq!(lines[1], (b"ok".to_vec(), false));
    }

    #[test]
    fn over_limit_empty_tail_is_still_a_line() {
        let lines = read_all(b"abcdef\n", 3);
        assert_eq!(lines, vec![(b"abc".to_vec(), true)]);
    }

    #[test]
    fn in_flight_table_tracks_cancel_and_drain() {
        let state = InFlight::new();
        let token = CancelToken::new();
        assert!(state.register(1, token.clone()));
        assert!(
            !state.register(1, CancelToken::new()),
            "duplicate ids are refused"
        );
        assert!(state.cancel(1));
        assert!(token.is_cancelled());
        assert!(
            state.cancel(1),
            "still in flight, repeated cancel keeps hitting"
        );
        state.finish(1);
        assert!(!state.cancel(1));
        let started = Instant::now();
        state.drain_bounded(Duration::from_millis(50));
        assert!(started.elapsed() < Duration::from_secs(1));

        let token = CancelToken::new();
        state.register(2, token.clone());
        state.cancel_all();
        assert!(token.is_cancelled());
        state.finish(2);
    }

    #[test]
    fn image_thumbnail_uses_its_own_pool() {
        assert_eq!(PoolKind::for_method("extract_frame"), PoolKind::Frame);
        assert_eq!(PoolKind::for_method("image_thumbnail"), PoolKind::Image);
        assert_eq!(PoolKind::for_method("parse_audio"), PoolKind::Short);
        assert_eq!(PoolKind::for_method("capabilities"), PoolKind::Short);
        assert_ne!(
            PoolKind::for_method("image_thumbnail"),
            PoolKind::for_method("extract_frame")
        );
    }

    #[test]
    fn image_pool_workers_do_not_exceed_available_parallelism() {
        assert_eq!(image_pool_worker_count(0), 1);
        assert_eq!(image_pool_worker_count(1), 1);
        assert_eq!(image_pool_worker_count(4), 4);
        assert_eq!(image_pool_worker_count(6), 6);
        assert_eq!(image_pool_worker_count(32), IMAGE_POOL_WORKERS);
    }
}
