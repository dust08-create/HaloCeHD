//! Shared helpers.

macro_rules! re {
    ($p:expr) => {{
        static R: std::sync::LazyLock<regex::Regex> = std::sync::LazyLock::new(|| regex::Regex::new($p).expect("valid regex"));
        &*R
    }};
}
pub(crate) use re;

/// A scratch directory removed on drop (tests).
#[cfg(test)]
pub struct Tmp(pub std::path::PathBuf);

#[cfg(test)]
impl Tmp {
    pub fn new(tag: &str) -> Self {
        let d = std::env::temp_dir().join(format!("gate-checks-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&d);
        std::fs::create_dir_all(&d).expect("temp dir");
        Tmp(d)
    }
    pub fn put(&self, rel: &str, text: &str) {
        let p = self.0.join(rel);
        std::fs::create_dir_all(p.parent().expect("parent")).expect("mkdir");
        std::fs::write(p, text).expect("write");
    }
}

#[cfg(test)]
impl Drop for Tmp {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}
