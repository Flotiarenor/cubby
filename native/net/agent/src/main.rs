use std::path::PathBuf;

use cubby_mesh_agent::runtime::AgentHandle;

struct Cli {
    version: bool,
    data_root: Option<PathBuf>,
    netd_ipc: Option<PathBuf>,
}

fn parse_args<I>(args: I) -> Result<Cli, String>
where
    I: IntoIterator<Item = String>,
{
    let mut version = false;
    let mut data_root = None;
    let mut netd_ipc = None;
    let args: Vec<String> = args.into_iter().collect();
    let mut i = 0;
    while i < args.len() {
        let arg = args[i].as_str();
        if let Some(val) = arg.strip_prefix("--data-root=") {
            if val.is_empty() {
                return Err("--data-root must not be empty".to_owned());
            }
            data_root = Some(PathBuf::from(val));
            i += 1;
            continue;
        }
        if let Some(val) = arg.strip_prefix("--netd-ipc=") {
            if val.is_empty() {
                return Err("--netd-ipc must not be empty".to_owned());
            }
            netd_ipc = Some(PathBuf::from(val));
            i += 1;
            continue;
        }
        match arg {
            "--version" => version = true,
            "--data-root" => {
                i += 1;
                if i >= args.len() || args[i].is_empty() {
                    return Err("--data-root requires a path".to_owned());
                }
                data_root = Some(PathBuf::from(&args[i]));
            }
            "--netd-ipc" => {
                i += 1;
                if i >= args.len() || args[i].is_empty() {
                    return Err("--netd-ipc requires a path".to_owned());
                }
                netd_ipc = Some(PathBuf::from(&args[i]));
            }
            other => return Err(format!("unknown argument: {other}")),
        }
        i += 1;
    }
    Ok(Cli {
        version,
        data_root,
        netd_ipc,
    })
}

#[tokio::main]
async fn main() {
    let cli = match parse_args(std::env::args().skip(1)) {
        Ok(cli) => cli,
        Err(err) => {
            eprintln!("cubby-mesh-agent: {err}");
            std::process::exit(2);
        }
    };
    if cli.version {
        println!(
            "cubby-mesh-agent {} (protocol 1, {})",
            env!("CARGO_PKG_VERSION"),
            cubby_net_core::platform_key()
        );
        return;
    }
    let Some(data_root) = cli.data_root else {
        eprintln!("cubby-mesh-agent: --data-root is required");
        std::process::exit(2);
    };
    let agent = match AgentHandle::new(data_root, cli.netd_ipc) {
        Ok(a) => a,
        Err(err) => {
            eprintln!("cubby-mesh-agent init failed: {err}");
            std::process::exit(1);
        }
    };
    if let Err(err) = agent
        .run_stdio_bridge(tokio::io::stdin(), tokio::io::stdout())
        .await
    {
        eprintln!("cubby-mesh-agent bridge error: {err}");
        std::process::exit(1);
    }
}
