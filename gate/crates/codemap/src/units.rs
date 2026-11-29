//! Byte quantities as shown (tools/ctx/views/units.py): binary KB / MB, three significant digits, exact title.

use crate::index::re;
use crate::py;
use regex::Regex;
use std::sync::LazyLock;

/// `human(value)`.
#[must_use]
pub fn human(value: i128) -> String {
    let n = value.unsigned_abs();
    let (unit, scale): (&str, u128) = if n >= 1 << 20 {
        ("MB", 1 << 20)
    } else if n >= 1024 {
        ("KB", 1024)
    } else {
        ("B", 1)
    };
    if value == 0 {
        return format!("0 {unit}");
    }
    // '.3g' of n / scale (exact: scale is a power of two), round half to even, then without trailing zeros
    let digits = (n / scale).to_string().len();
    let p = 3 - i32::try_from(digits).unwrap_or(3);
    let (num, den) = if p >= 0 { (n * 10u128.pow(p.unsigned_abs()), scale) } else { (n, scale * 10u128.pow(p.unsigned_abs())) };
    let mut m = num / den;
    let rem = num % den;
    if 2 * rem > den || (2 * rem == den && m % 2 == 1) {
        m += 1;
    }
    let mut p = p;
    if m >= 1000 {
        m /= 10;
        p -= 1;
    }
    let mut s = if p <= 0 {
        (m * 10u128.pow(p.unsigned_abs())).to_string()
    } else {
        let t = format!("{m:0>width$}", width = usize::try_from(p).unwrap_or(0) + 1);
        let k = t.len() - usize::try_from(p).unwrap_or(0);
        let f = format!("{}.{}", &t[..k], &t[k..]);
        f.trim_end_matches('0').trim_end_matches('.').to_owned()
    };
    if value < 0 {
        s.insert(0, '-');
    }
    format!("{s} {unit}")
}

/// `size(value)`.
#[must_use]
pub fn size(value: i128) -> String {
    format!("<span title=\"{value} bytes\">{}</span>", human(value))
}

static PROSE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(-?[\d,]+(?:\.\d+)?)\s*(bytes|KiB|MiB|KB|MB|B)\b").expect("valid regex"));

/// `prose(text, escape)`: literal prose byte quantities become `size()` spans.
///
/// # Errors
/// A quantity Python's `float()` rejects (a run of commas).
pub fn prose(text: &str, escape: bool) -> Result<String, String> {
    let text = if escape { py::html_escape(text) } else { text.to_owned() };
    let mut out = String::with_capacity(text.len());
    let mut last = 0;
    let mut pos = 0;
    while pos <= text.len() {
        let Some(c) = PROSE.captures_at(&text, pos) else { break };
        let m = c.get(0).expect("match");
        let ok = text[..m.start()].chars().next_back().is_none_or(|p| !(py::word(p) || p == '.'));
        if !ok {
            pos = m.start() + text[m.start()..].chars().next().map_or(1, char::len_utf8);
            continue;
        }
        let num: String = c[1].chars().filter(|&ch| ch != ',').collect();
        let v: f64 = num.parse().map_err(|_| format!("could not convert string to float: {}", py::repr_str(&num)))?;
        let mult = match &c[2] {
            "KB" | "KiB" => 1024.0,
            "MB" | "MiB" => 1_048_576.0,
            _ => 1.0,
        };
        out.push_str(&text[last..m.start()]);
        #[allow(clippy::cast_possible_truncation)]
        let bytes = (v * mult).trunc() as i128;
        out.push_str(&size(bytes));
        last = m.end();
        pos = m.end();
    }
    out.push_str(&text[last..]);
    Ok(out)
}

/// `re.split(pattern_with_one_group, text)`: unmatched pieces at even indices, matches at odd ones.
#[must_use]
pub fn split_keep(r: &Regex, text: &str) -> Vec<String> {
    let mut out = Vec::new();
    let mut last = 0;
    for m in r.find_iter(text) {
        out.push(text[last..m.start()].to_owned());
        out.push(m.as_str().to_owned());
        last = m.end();
    }
    out.push(text[last..].to_owned());
    out
}

/// `markdown_sizes(text)`: fences kept literal, sizes in prose and size-bearing inline code get titles.
///
/// # Errors
/// As `prose`.
pub fn markdown_sizes(text: &str) -> Result<String, String> {
    let mut chunks = split_keep(re!(r"(?s)```[^\n]*\n.*?```"), text);
    for i in (0..chunks.len()).step_by(2) {
        let mut parts = split_keep(re!(r"`[^`\n]+`"), &chunks[i]);
        for (j, part) in parts.iter_mut().enumerate() {
            if j % 2 == 1 {
                if re!(r"\d\s*(?:bytes|KiB|MiB|KB|MB|B)\b").is_match(part) {
                    let inner = &part[1..part.len() - 1];
                    *part = format!("<code>{}</code>", prose(inner, true)?);
                }
            } else {
                *part = prose(part, false)?;
            }
        }
        chunks[i] = parts.concat();
    }
    Ok(chunks.concat())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn binary_units_and_exact_titles() {
        for (n, e) in [(725, "725 B"), (140_288, "137 KB"), (44_564_480, "42.5 MB"), (-140_288, "-137 KB"), (0, "0 B")] {
            assert_eq!(human(n), e);
            assert!(size(n).contains(&format!("title=\"{n} bytes\"")));
        }
        assert_eq!(human(1152), "1.12 KB");
        assert_eq!(human(1_023_999), "1000 KB");
        assert_eq!(human(1024), "1 KB");
        assert_eq!(prose("a 12 KB, x2 B and 1,024 bytes", false).unwrap(), format!("a {}, x2 B and {}", size(12288), size(1024)));
        assert!(prose("1 , B", false).is_err());
    }
}
