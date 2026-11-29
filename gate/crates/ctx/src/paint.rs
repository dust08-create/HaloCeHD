//! The optional offline browser paint proof (was tools/ctx/views/paint.py): supply a local Chrome. Installs no
//! browser and leaves the bundle alone; writes an instrumented copy of docs/codemap/map.html, screenshots and
//! paint-metrics.json to `--out`. Tall drill-down views may scroll; slides must fit 1400x900, and the phone page must
//! not overflow sideways.

use std::fmt::Write as _;
use std::io::Read as _;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

use codemap::json::{self, Dumps, Value};
use codemap::py;
use regex::Regex;

use crate::text::{os_error, repr_list};

const PROBE: &str = r"<script>window.addEventListener('load',()=>setTimeout(()=>{
 const main=document.querySelector('main'),q=s=>[...document.querySelectorAll(s)];
 document.body.dataset.probe=JSON.stringify({width:innerWidth,height:innerHeight,
 scrollWidth:document.documentElement.scrollWidth,scrollHeight:document.documentElement.scrollHeight,
 main:main.getBoundingClientRect().toJSON(),heading:main.querySelector('h2')?.textContent,
 figures:q('figure').map(s=>({title:s.querySelector('strong').textContent,height:s.offsetHeight})),
 errors:window.paintErrors||[]});},500));</script>";
const ERRORS: &str =
    r#"<head><script>window.paintErrors=[];window.addEventListener("error",e=>window.paintErrors.push(e.message));</script>"#;
const USAGE: &str = "usage: gate paint [-h] --browser BROWSER --out OUT [--root DIR]";

/// `Path.as_uri()` of an absolute path.
fn as_uri(p: &Path) -> String {
    let mut s = String::from("file://");
    for b in p.display().to_string().bytes() {
        if b.is_ascii_alphanumeric() || b"/_.-~".contains(&b) {
            s.push(char::from(b));
        } else {
            let _ = write!(s, "%{b:02X}");
        }
    }
    s
}

/// `Path.resolve()` (non-strict): canonical when it exists, else made absolute.
fn resolve(p: &Path) -> PathBuf {
    p.canonicalize().unwrap_or_else(|_| std::env::current_dir().map_or_else(|_| p.to_path_buf(), |d| d.join(p)))
}

/// `subprocess.run(argv, capture_output=True, text=True, timeout=60)`: (stdout, stderr).
fn run(argv: &[String]) -> Result<(String, String), String> {
    let mut child = Command::new(&argv[0])
        .args(&argv[1..])
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| os_error(&e, Path::new(&argv[0])))?;
    let mut out = child.stdout.take().expect("piped stdout");
    let mut err = child.stderr.take().expect("piped stderr");
    let ro = std::thread::spawn(move || {
        let mut b = Vec::new();
        let _ = out.read_to_end(&mut b);
        b
    });
    let re = std::thread::spawn(move || {
        let mut b = Vec::new();
        let _ = err.read_to_end(&mut b);
        b
    });
    let deadline = Instant::now() + Duration::from_secs(60);
    loop {
        match child.try_wait() {
            Ok(Some(_)) => break,
            Ok(None) if Instant::now() >= deadline => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(format!("subprocess.TimeoutExpired: Command '{}' timed out after 60 seconds", repr_list(argv)));
            }
            Ok(None) => std::thread::sleep(Duration::from_millis(20)),
            Err(e) => return Err(format!("OSError: {e}")),
        }
    }
    let text = |b: Vec<u8>| py::newlines(&String::from_utf8_lossy(&b));
    Ok((text(ro.join().unwrap_or_default()), text(re.join().unwrap_or_default())))
}

/// A probe number as Python prints it, `?` when absent.
fn shown(v: Option<&Value>) -> String {
    match v {
        Some(Value::Int(n)) => n.to_string(),
        Some(Value::Float(f)) => py::float_repr(*f),
        Some(Value::Str(s)) => s.clone(),
        Some(Value::Bool(b)) => if *b { "True" } else { "False" }.into(),
        Some(Value::Null) => "None".into(),
        Some(other) => json::dumps(other, Dumps::default()),
        None => "?".into(),
    }
}

fn num(v: Option<&Value>, default: i128) -> f64 {
    #[allow(clippy::cast_precision_loss)]
    match v {
        Some(Value::Int(n)) => *n as f64,
        Some(Value::Float(f)) => *f,
        Some(Value::Bool(b)) => f64::from(u8::from(*b)),
        _ => default as f64,
    }
}

fn truthy(v: Option<&Value>) -> bool {
    match v {
        None | Some(Value::Null) => false,
        Some(Value::Bool(b)) => *b,
        Some(Value::Int(n)) => *n != 0,
        Some(Value::Float(f)) => *f != 0.0,
        Some(Value::Str(s)) => !s.is_empty(),
        Some(Value::Arr(a)) => !a.is_empty(),
        Some(Value::Obj(o)) => !o.is_empty(),
    }
}

fn field<'a>(m: &'a Value, k: &str) -> Option<&'a Value> {
    match m {
        Value::Obj(o) => o.iter().find(|(x, _)| x == k).map(|(_, v)| v),
        _ => None,
    }
}

fn paint(browser: &Path, out: &Path, root: &Path) -> Result<i32, String> {
    let dest = resolve(out);
    std::fs::create_dir_all(&dest).map_err(|e| os_error(&e, &dest))?;
    let source = root.join("docs/codemap");
    for name in ["map-data.js", "source-data.js"] {
        let target = dest.join(name);
        if !target.exists() {
            #[cfg(unix)]
            std::os::unix::fs::symlink(source.join(name), &target).map_err(|e| os_error(&e, &target))?;
            #[cfg(not(unix))]
            std::fs::copy(source.join(name), &target).map_err(|e| os_error(&e, &target))?;
        }
    }
    let page = crate::text::read_text(&source.join("map.html"))?.replacen("<head>", ERRORS, usize::MAX);
    let html = dest.join("map.html");
    std::fs::write(&html, page.replace("</body>", &format!("{PROBE}</body>"))).map_err(|e| os_error(&e, &html))?;
    let modules = json::parse(&crate::text::read_text(&root.join("docs/modules/modules.json"))?)?;
    let mut cases: Vec<(String, String, i128, i128, bool)> = vec![("shape".into(), String::new(), 1400, 900, true)];
    if let Value::Obj(o) = &modules {
        cases.extend(o.iter().map(|(m, _)| (m.clone(), format!("#view=brief&module={m}"), 1400, 900, true)));
    }
    cases.push(("phone".into(), "#view=shape".into(), 390, 844, false));
    cases.extend(["calls", "flow", "memory"].iter().map(|v| (format!("view-{v}"), format!("#view={v}"), 1400, 900, false)));
    let probe = Regex::new(r#"data-probe="([^"]+)""#).expect("valid regex");
    let browser = resolve(browser).display().to_string();
    let uri = as_uri(&html);
    let (mut result, mut failed): (Vec<(String, Value)>, Vec<String>) = (Vec::new(), Vec::new());
    for (name, hash, width, height, slide) in &cases {
        let argv: Vec<String> = [
            browser.as_str(),
            "--headless",
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--disable-gpu",
            "--disable-background-networking",
            "--hide-scrollbars",
            "--allow-file-access-from-files",
            "--virtual-time-budget=1500",
            &format!("--window-size={width},{height}"),
            "--dump-dom",
            &format!("--screenshot={}", dest.join(format!("{name}.png")).display()),
            &format!("{uri}{hash}"),
        ]
        .iter()
        .map(|s| (*s).to_owned())
        .collect();
        let (stdout, stderr) = run(&argv)?;
        let metrics = if let Some(c) = probe.captures(&stdout) {
            json::parse(&crate::page::unescape(&c[1])).map_err(|e| format!("json.decoder.JSONDecodeError: {e}"))?
        } else {
            let n = py::len(&stderr);
            let tail: String = stderr.chars().skip(n.saturating_sub(1000)).collect();
            Value::Obj(vec![("errors".into(), Value::Arr(vec![Value::Str(tail)]))])
        };
        let (sw, sh) = (field(&metrics, "scrollWidth"), field(&metrics, "scrollHeight"));
        #[allow(clippy::cast_precision_loss)]
        let (w, h) = (*width as f64, *height as f64);
        if truthy(field(&metrics, "errors")) || num(sw, width + 1) > w || (*slide && num(sh, height + 1) > h) {
            failed.push(name.clone());
        }
        let errors = match field(&metrics, "errors") {
            Some(Value::Arr(a)) => a.len(),
            Some(Value::Str(s)) => py::len(s),
            Some(Value::Obj(o)) => o.len(),
            _ => 0,
        };
        println!("{name}: {} × {}; errors={errors}", shown(sw), shown(sh));
        result.push((name.clone(), metrics));
    }
    let path = dest.join("paint-metrics.json");
    let text = json::dumps(&Value::Obj(result), Dumps { ensure_ascii: true, indent: Some(2), ..Dumps::default() });
    std::fs::write(&path, format!("{text}\n")).map_err(|e| os_error(&e, &path))?;
    if !failed.is_empty() {
        eprintln!("Paint/fit failures: {}", failed.join(", "));
        return Ok(1);
    }
    println!("All {} offline painted views passed.", cases.len());
    Ok(0)
}

/// `paint.py --browser CHROME --out DIR`; `--root` names the checkout (default: this one).
#[must_use]
pub fn main(args: &[String]) -> i32 {
    let (mut browser, mut out, mut root) = (None, None, crate::root());
    let mut it = args.iter();
    while let Some(a) = it.next() {
        match a.as_str() {
            "-h" | "--help" => {
                println!("{USAGE}\n\nOptional offline browser paint proof; supply a local Chrome.");
                return 0;
            }
            "--browser" | "--out" | "--root" => {
                let Some(v) = it.next().filter(|v| crate::is_value(v)) else {
                    return crate::usage_error(USAGE, "gate paint", &format!("argument {a}: expected one argument"));
                };
                let v = PathBuf::from(v);
                match a.as_str() {
                    "--browser" => browser = Some(v),
                    "--out" => out = Some(v),
                    _ => root = v,
                }
            }
            _ => return crate::usage_error(USAGE, "gate paint", &format!("unrecognized arguments: {a}")),
        }
    }
    let missing: Vec<&str> = [("--browser", browser.is_none()), ("--out", out.is_none())].iter().filter(|x| x.1).map(|x| x.0).collect();
    let (Some(browser), Some(out)) = (browser, out) else {
        return crate::usage_error(USAGE, "gate paint", &format!("the following arguments are required: {}", missing.join(", ")));
    };
    match paint(&browser, &out, &root) {
        Ok(code) => code,
        Err(e) => {
            eprintln!("{e}");
            1
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn uri_and_probe_numbers() {
        assert_eq!(as_uri(Path::new("/tmp/a b/map.html")), "file:///tmp/a%20b/map.html");
        assert_eq!(shown(Some(&Value::Int(1400))), "1400");
        assert_eq!(shown(None), "?");
        assert!(!truthy(Some(&Value::Arr(vec![]))));
        assert!((num(None, 901) - 901.0).abs() < f64::EPSILON);
    }
}
