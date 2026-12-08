//! The description inventory and its authored text (tools/ctx/codemap.py `description_inventory`,
//! `read_descriptions`, `description_errors`): stable ids `kind:path:name[:occurrence]`, one row each in
//! docs/codemap/descriptions.tsv.

use std::collections::HashMap;
use std::path::Path;

use crate::index::{Index, fnmatch};
use crate::json;
use crate::py;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Raw {
    Module,
    File,
    Func(usize),
    Buf(usize),
}

#[derive(Debug, Clone)]
pub struct Item {
    pub id: String,
    pub kind: &'static str,
    /// the module name (Module), the path (File), else the indexed record
    pub name: String,
    pub raw: Raw,
    pub module: String,
}

#[derive(Debug, Clone, Default)]
pub struct Items {
    pub list: Vec<Item>,
    pub at: HashMap<String, usize>,
}

impl Items {
    #[must_use]
    pub fn get(&self, k: &str) -> Option<&Item> {
        self.at.get(k).map(|&i| &self.list[i])
    }
    #[must_use]
    pub fn contains(&self, k: &str) -> bool {
        self.at.contains_key(k)
    }
    fn add(&mut self, seen: &mut HashMap<String, usize>, base: String, kind: &'static str, name: String, raw: Raw, module: String) {
        let n = seen.entry(base.clone()).or_default();
        *n += 1;
        let id = if *n > 1 { format!("{base}:{n}") } else { base };
        let item = Item { id: id.clone(), kind, name, raw, module };
        if let Some(&i) = self.at.get(&id) {
            self.list[i] = item;
        } else {
            self.at.insert(id, self.list.len());
            self.list.push(item);
        }
    }
}

/// docs/modules/modules.json: module -> globs, in file order.
///
/// # Errors
/// Missing or not a JSON object of string lists.
pub fn modules(root: &Path) -> Result<Vec<(String, Vec<String>)>, String> {
    let v = json::parse(&py::read_text(&root.join("docs/modules/modules.json"))?)?;
    let json::Value::Obj(o) = v else { return Err("modules.json is not an object".into()) };
    Ok(o.into_iter().map(|(k, v)| (k, v.arr().iter().map(|g| g.str().to_owned()).collect())).collect())
}

/// `views.shape.owner(path, modules)`: the first module with a matching glob.
#[must_use]
pub fn owner<'a>(path: &str, modules: &'a [(String, Vec<String>)]) -> Option<&'a str> {
    modules.iter().find(|(_, g)| g.iter().any(|p| fnmatch(path, p))).map(|(m, _)| m.as_str())
}

/// `description_inventory(index)`.
///
/// # Errors
/// modules.json is unreadable, or a src/ file has no or several module owners.
pub fn inventory(ix: &Index) -> Result<Items, String> {
    let modules = modules(&ix.root)?;
    let owner = |path: &str| -> Result<String, String> {
        let m: Vec<&str> = modules.iter().filter(|(_, g)| g.iter().any(|p| fnmatch(path, p))).map(|(m, _)| m.as_str()).collect();
        if path.starts_with("src/") && m.len() != 1 {
            return Err(format!("{path} has {} module owners", m.len()));
        }
        Ok(m.first().map_or_else(|| "tooling".to_owned(), |s| (*s).to_owned()))
    };
    let mut items = Items::default();
    let mut seen = HashMap::new();
    for (m, _) in &modules {
        items.add(&mut seen, format!("module:{m}"), "module", m.clone(), Raw::Module, m.clone());
    }
    for path in ix.files.keys() {
        items.add(&mut seen, format!("file:{path}"), "file", path.clone(), Raw::File, owner(path)?);
    }
    for (i, s) in ix.symbols.iter().enumerate() {
        items.add(&mut seen, format!("function:{}:{}", s.file, s.name), "function", s.name.clone(), Raw::Func(i), owner(&s.file)?);
    }
    for (i, r) in ix.resources.iter().enumerate() {
        if r.transient {
            continue;
        }
        items.add(&mut seen, format!("buffer:{}:{}:{}", r.file, r.name, r.kind), "buffer", r.name.clone(), Raw::Buf(i), owner(&r.file)?);
    }
    Ok(items)
}

#[derive(Debug, Clone, Default)]
pub struct Desc {
    pub id: String,
    pub kind: Option<String>,
    pub owner_text: Option<String>,
    pub agent_text: Option<String>,
}

impl Desc {
    #[must_use]
    pub fn owner(&self) -> &str {
        self.owner_text.as_deref().unwrap_or("")
    }
    #[must_use]
    pub fn agent(&self) -> &str {
        self.agent_text.as_deref().unwrap_or("")
    }
}

/// `read_descriptions(root)`: id -> row, file order.
///
/// # Errors
/// Unreadable, a wrong header, or a repeated id.
pub fn read(root: &Path) -> Result<(Vec<Desc>, HashMap<String, usize>), String> {
    let text = py::read_raw(&root.join("docs/codemap/descriptions.tsv"))?;
    let (header, rows) = py::dict_rows(&text);
    if header != ["id", "kind", "owner_text", "agent_text"] {
        return Err("descriptions.tsv header must be id, kind, owner_text, agent_text".into());
    }
    let mut list = Vec::new();
    let mut at = HashMap::new();
    let n = rows.len();
    for r in rows {
        let mut it = r.into_iter();
        let d = Desc {
            id: it.next().flatten().unwrap_or_default(),
            kind: it.next().flatten(),
            owner_text: it.next().flatten(),
            agent_text: it.next().flatten(),
        };
        if let Some(&i) = at.get(&d.id) {
            list[i] = d;
        } else {
            at.insert(d.id.clone(), list.len());
            list.push(d);
        }
    }
    if list.len() != n {
        return Err("duplicate description ids".into());
    }
    Ok((list, at))
}

pub const PLACEHOLDERS: [&str; 2] = [
    "The specific effect and calling restrictions of this routine are not established.",
    "The meaning and update timing of this stored value or allocation are not established.",
];

/// The prefix `gate prep` prints on an agent text drafted from the leading comment (#498): a row that keeps it was not rewritten.
pub const DRAFT_MARK: &str = "draft, rewrite:";

/// `description_errors(descriptions)`.
#[must_use]
pub fn errors(rows: &[Desc]) -> Vec<String> {
    let mut errors = Vec::new();
    let (mut functions, mut unresolved) = (0usize, 0usize);
    for row in rows {
        let key = &row.id;
        if py::len(row.owner()) > 320 {
            errors.push(format!("owner_text exceeds 320 characters: {key}"));
        }
        let norm: Vec<String> = [row.owner(), row.agent()].iter().map(|t| py::casefold(&py::squash(py::strip(t)))).collect();
        if PLACEHOLDERS.iter().any(|s| norm.iter().any(|t| t.contains(&py::casefold(s)))) {
            errors.push(format!("placeholder description: {key}"));
        }
        if norm.iter().any(|t| t.starts_with(DRAFT_MARK)) {
            errors.push(format!("unrewritten DRAFT description: {key}"));
        }
        if !norm[0].is_empty() && norm[1].contains(&norm[0]) {
            errors.push(format!("agent repeats owner description: {key}"));
        }
        if row.kind.as_deref() == Some("function") {
            functions += 1;
            unresolved += usize::from(norm.iter().any(|t| t.starts_with("unclear:")));
        }
    }
    if unresolved * 100 > functions * 3 {
        errors.push(format!("unclear function descriptions exceed 3%: {unresolved}/{functions}"));
    }
    errors
}

#[cfg(test)]
mod tests {
    use super::*;

    fn row(kind: &str, owner: &str, agent: &str) -> Desc {
        Desc { id: "sample".into(), kind: Some(kind.into()), owner_text: Some(owner.into()), agent_text: Some(agent.into()) }
    }

    #[test]
    fn description_placeholders_and_repeated_prose_are_rejected() {
        let ok = row("buffer", "Keeps the latest picture for capture.", "Storage: capture pointer; written after the copy completes.");
        assert_eq!(errors(std::slice::from_ref(&ok)), [] as [std::string::String; 0]);
        for sentence in PLACEHOLDERS {
            let mut bad = ok.clone();
            bad.owner_text = Some(format!("unclear: {sentence}"));
            assert!(errors(&[bad]).iter().any(|e| e.contains("placeholder")));
            let mut bad = ok.clone();
            bad.agent_text = Some(format!("unclear: {sentence}"));
            assert!(errors(&[bad]).iter().any(|e| e.contains("placeholder")));
        }
        let o = ok.owner().to_owned();
        for agent in
            [o.clone(), format!("Contract: {o} Requires a live target."), format!("contract: {}", o.to_uppercase().replace(' ', "  "))]
        {
            let mut bad = ok.clone();
            bad.agent_text = Some(agent);
            assert!(errors(&[bad]).iter().any(|e| e.contains("repeats owner")));
        }
    }

    #[test]
    fn overview_length_boundary() {
        let mut r = row("buffer", &"x".repeat(320), "Storage: test allocation.");
        assert_eq!(errors(&[r.clone()]), [] as [std::string::String; 0]);
        r.owner_text = Some("x".repeat(321));
        assert!(errors(&[r]).iter().any(|e| e.contains("exceeds 320")));
    }

    #[test]
    fn unclear_function_limit_is_three_percent_and_counts_rows_once() {
        let mut rows: Vec<Desc> = (0..100)
            .map(|i| Desc {
                id: i.to_string(),
                ..row("function", "Draws the current picture.", "Entry: draw(target); writes the supplied target.")
            })
            .collect();
        for r in rows.iter_mut().take(3) {
            r.owner_text = Some("unclear: target selected through an absent runtime table.".into());
            r.agent_text = Some("unclear: caller data for that table is not in this fixture.".into());
        }
        rows.push(Desc {
            id: "buffer".into(),
            ..row("buffer", "unclear: external layout absent.", "Storage: external memory; no declaration in fixture.")
        });
        assert_eq!(errors(&rows), [] as [std::string::String; 0]);
        rows[3].agent_text = Some("unclear: destination supplied by unavailable runtime configuration.".into());
        assert!(errors(&rows).iter().any(|e| e.contains("exceed 3%")));
    }
}
