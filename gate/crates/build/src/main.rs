//! `h720-build`: the build (`tools/build.py`'s argv) and the questions its Python callers ask; see [`build::cli`].
#![forbid(unsafe_code)]

use std::io::Write as _;
use std::process::ExitCode;

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let (code, out) = build::cli::main(&args);
    if !out.is_empty() {
        let _ = std::io::stdout().write_all(out.as_bytes());
    }
    let _ = std::io::stdout().flush();
    ExitCode::from(u8::try_from(code).unwrap_or(1))
}
