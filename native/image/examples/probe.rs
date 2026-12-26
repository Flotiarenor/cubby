//! 试验用命令行入口：逐项调用 `cubby-image`，供与 Pillow 的样本对拍使用。

use std::path::Path;
use std::process::ExitCode;

fn run(args: &[String]) -> Result<(), Box<dyn std::error::Error>> {
    match args.get(1).map(String::as_str) {
        Some("info") => {
            let (width, height) = cubby_image::image_dimensions(Path::new(&args[2]))?;
            println!("{width}x{height}");
        }
        Some("dhash") => {
            println!("{:016x}", cubby_image::dhash(Path::new(&args[2]))?);
        }
        Some("thumb") => {
            let max_size: u32 = args[3].parse()?;
            let quality: u8 = args[4].parse()?;
            let bytes = cubby_image::thumbnail_jpeg(Path::new(&args[2]), max_size, quality)?;
            std::fs::write(&args[5], bytes)?;
        }
        Some("gif-webp") => {
            let bytes = cubby_image::gif_to_webp_lossless(Path::new(&args[2]))?;
            std::fs::write(&args[3], bytes)?;
        }
        Some("strips") => {
            let data = std::fs::read(&args[2])?;
            let segments: u32 = args[3].parse()?;
            let quality: u8 = args[4].parse()?;
            let bytes = cubby_image::reorder_strips_jpeg(&data, segments, quality)?;
            std::fs::write(&args[5], bytes)?;
        }
        _ => {
            eprintln!("usage: probe <info|dhash|thumb|gif-webp|strips> <input> [args...]");
            return Err("invalid arguments".into());
        }
    }
    Ok(())
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().collect();
    match run(&args) {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("probe failed: {error}");
            ExitCode::FAILURE
        }
    }
}
