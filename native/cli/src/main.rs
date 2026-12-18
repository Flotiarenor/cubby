//! `cubby-kernel`：Cubby 原生内核 sidecar 的进程入口。
//!
//! 只处理命令行参数与退出码；协议循环、线程池与 stdin/stdout 的字节上限在
//! `server` 模块。stdout 只写协议行（`--version` 除外），人类日志只写 stderr。

mod server;

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    match args.as_slice() {
        [] => {}
        [flag] if flag == "--version" => {
            println!("{}", cubby_kernel_core::version_line());
            return;
        }
        _ => {
            eprintln!("usage: cubby-kernel [--version]");
            std::process::exit(2);
        }
    }
    let code = server::run();
    // 退出前清理平台临时资源（Linux 的 GStreamer 临时 registry 文件）。
    cubby_kernel_core::decoder::cleanup_platform_environment();
    std::process::exit(code);
}
