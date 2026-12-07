//! Loading and checking the `skills/` tree that the plugin serves.
//!
//! Claude Code loads a `SKILL.md` whose frontmatter does not parse with empty
//! metadata instead of refusing it, and `claude plugin validate` does not look
//! inside skills, so a misfiled or malformed skill drops out of the listing with
//! no error anywhere. [`load`] refuses every such case, so the check that runs
//! in CI fails where Claude Code would stay quiet.
//!
//! Claude Code loads a plugin's skills from `skills/<name>/SKILL.md` and, for
//! each path `plugin.json` lists under `skills`, from `<path>/SKILL.md` or
//! `<path>/<name>/SKILL.md`. A skill at any other depth is not loaded. Observed
//! on Claude Code 2.1.306.
//!
//! A skill directory may be a symlink to a directory elsewhere in the
//! repository; a git install of the plugin replaces each symlink with a copy of
//! its target. So every path here is resolved lexically from the resolved
//! skills root ([`located`], [`normalize`]): a skill is judged where it is
//! listed, and `..` steps out of the listed directory, not the target.
//! Loading in place (a local-directory marketplace or `--plugin-dir`) may
//! resolve `..` through the link instead, so a `${CLAUDE_SKILL_DIR}` path must
//! exist under both readings. A link's target, followed, must stay inside the
//! repository ([`repository`]): git stores a link out of it as a link, and a
//! clone does not carry what it points at. Every link followed must be
//! relative ([`follow`]): an absolute one dangles in a clone on another host.

use std::{
    collections::BTreeMap,
    path::{Component, Path, PathBuf},
};

use anyhow::{bail, Context, Result};
use serde::Deserialize;

/// The Agent Skills limit on one skill's `description`, on which pi warns.
/// Claude Code truncates at 1,536, so this is the tighter of the two.
pub const MAX_DESCRIPTION_CHARS: usize = 1024;

/// The variable Claude Code substitutes with a skill's own directory when it
/// loads the skill's body.
const SKILL_DIR_VAR: &str = "${CLAUDE_SKILL_DIR}/";

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Frontmatter {
    name: String,
    description: String,
}

#[derive(Clone, Debug)]
pub struct Skill {
    pub name: String,
    pub description: String,
    pub body: String,
    pub dir: PathBuf,
}

/// Loads every skill under `root` and checks the whole tree.
///
/// A directory holding a `SKILL.md` is a skill; one holding only directories is
/// a grouping level. `listed` holds the paths `plugin.json` names, from
/// [`listed_skill_dirs`]. Fails on a skill whose directory is not in `listed`
/// and whose parent is neither `root` nor in `listed`, on a listed path outside
/// `root`, on a directory that is neither a skill nor a group, on frontmatter
/// that is not valid YAML with exactly `name` and `description`, on a `name` that
/// differs from its directory or breaks the Agent Skills name rule, on an
/// empty or over-long description, on two skills with one name, on a
/// `${CLAUDE_SKILL_DIR}` path that names no file inside `root`, on one that
/// names no file when `..` is resolved through symlinks, on a skill directory
/// or named path whose links lead outside the repository ([`repository`]), on
/// an absolute symlink in either, and on a name a `references/*.md` file gives
/// as beside it that is not.
pub fn load(root: &Path, listed: &[PathBuf]) -> Result<Vec<Skill>> {
    if !root.is_dir() {
        bail!("{} is not a directory", root.display());
    }
    let mut skills = Vec::new();
    collect(root, &mut skills)?;
    if skills.is_empty() {
        bail!("{} holds no skills", root.display());
    }
    let given = root;
    let root = root
        .canonicalize()
        .with_context(|| format!("failed to resolve {}", root.display()))?;
    check_listed(given, &root, listed, &skills)?;
    let mut by_name: BTreeMap<String, Skill> = BTreeMap::new();
    for skill in skills {
        if let Some(existing) = by_name.get(&skill.name) {
            bail!(
                "two skills claim the name {:?}: {} and {}",
                skill.name,
                existing.dir.display(),
                skill.dir.display()
            );
        }
        by_name.insert(skill.name.clone(), skill);
    }
    let repo = repository(&root);
    for skill in by_name.values() {
        let target = follow(&located(given, &root, skill))
            .with_context(|| format!("in skill {:?}", skill.name))?;
        if !target.starts_with(&repo) {
            bail!(
                "skill {:?} is a link to {}, outside the repository {}",
                skill.name,
                target.display(),
                repo.display()
            );
        }
        check_skill_dir_paths(given, &root, &repo, skill)?;
        check_beside_names(skill)?;
    }
    Ok(by_name.into_values().collect())
}

/// The skill directories a plugin's `plugin.json` adds through its `skills`
/// field (a path or a list of paths, relative to the plugin root), resolved.
/// A plugin with no manifest, or a manifest with no `skills`, adds none.
pub fn listed_skill_dirs(plugin_root: &Path) -> Result<Vec<PathBuf>> {
    let manifest = plugin_root.join(".claude-plugin/plugin.json");
    if !manifest.is_file() {
        return Ok(Vec::new());
    }
    let raw = std::fs::read_to_string(&manifest)
        .with_context(|| format!("failed to read {}", manifest.display()))?;
    let json: serde_json::Value = serde_json::from_str(&raw)
        .with_context(|| format!("{} is not valid JSON", manifest.display()))?;
    let paths: Vec<&str> = match json.get("skills") {
        None => Vec::new(),
        Some(serde_json::Value::String(path)) => vec![path],
        Some(serde_json::Value::Array(paths)) => paths
            .iter()
            .map(|p| p.as_str().context("`skills` entries must be strings"))
            .collect::<Result<_>>()?,
        Some(_) => bail!(
            "`skills` in {} must be a string or a list",
            manifest.display()
        ),
    };
    let plugin_root = plugin_root
        .canonicalize()
        .with_context(|| format!("failed to resolve {}", plugin_root.display()))?;
    paths
        .into_iter()
        .map(|path| {
            let dir = normalize(&plugin_root.join(path));
            if !dir.is_dir() {
                bail!(
                    "`skills` in {} lists {path}, which does not exist",
                    manifest.display()
                );
            }
            Ok(dir)
        })
        .collect()
}

/// The plugin root for a skills directory: the parent of its resolved path,
/// so `.` run from inside `skills/` and `skills/group/..` both find the
/// manifest beside `skills/`. A path that does not resolve is used as given,
/// and [`load`] reports it.
pub fn plugin_root(skills: &Path) -> PathBuf {
    let resolved = skills
        .canonicalize()
        .unwrap_or_else(|_| skills.to_path_buf());
    match resolved.parent() {
        Some(p) if !p.as_os_str().is_empty() => p.to_path_buf(),
        _ => PathBuf::from("."),
    }
}

/// The repository holding the resolved skills root: its nearest ancestor with
/// a `.git` entry (a directory, or a file in a worktree) or a
/// `.claude-plugin/marketplace.json`, the root of what a git install clones.
/// The marketplace manifest covers a tree with no `.git`, such as a GitHub
/// tarball a CI system builds from. With neither, the root itself.
fn repository(root: &Path) -> PathBuf {
    root.ancestors()
        .find(|dir| {
            dir.join(".git").exists() || dir.join(".claude-plugin/marketplace.json").is_file()
        })
        .unwrap_or(root)
        .to_path_buf()
}

/// Resolves every symlink in the absolute path `path`, so `..` after a link
/// steps out of the link's target; a `..` after a missing component or a file
/// is resolved lexically. Unlike `canonicalize`, it returns the path a missing
/// file would have, and fails on an absolute link and on more than 40 links (a
/// loop). `path` comes from the resolved skills root, so the components above
/// it hold no links.
fn follow(path: &Path) -> Result<PathBuf> {
    let mut out = PathBuf::new();
    let mut pending: Vec<std::ffi::OsString> = Vec::new();
    for part in path.components().rev() {
        match part {
            Component::Prefix(_) | Component::RootDir => out.push(part),
            other => pending.push(other.as_os_str().to_owned()),
        }
    }
    let mut links = 0;
    while let Some(part) = pending.pop() {
        if part == "." {
            continue;
        }
        if part == ".." {
            out.pop();
            continue;
        }
        let next = out.join(&part);
        let is_link = std::fs::symlink_metadata(&next).is_ok_and(|m| m.file_type().is_symlink());
        if !is_link {
            out = next;
            continue;
        }
        links += 1;
        if links > 40 {
            bail!("more than 40 symlinks resolving {}", path.display());
        }
        let target = std::fs::read_link(&next)
            .with_context(|| format!("failed to read the link {}", next.display()))?;
        if target.is_absolute() {
            bail!(
                "{} is an absolute symlink to {}; a clone on another host has the link \
                 and not its target, so make it relative",
                next.display(),
                target.display()
            );
        }
        pending.extend(target.components().rev().map(|c| c.as_os_str().to_owned()));
    }
    Ok(out)
}

/// Removes `.` and resolves `..` against the preceding component, without
/// following symlinks.
fn normalize(path: &Path) -> PathBuf {
    let mut out = PathBuf::new();
    for part in path.components() {
        match part {
            Component::CurDir => {}
            Component::ParentDir => {
                out.pop();
            }
            other => out.push(other),
        }
    }
    out
}

/// Where `skill` sits under the resolved skills root `root`, given that
/// `collect` found it under `given`. Symlinks below the root are not followed.
fn located(given: &Path, root: &Path, skill: &Skill) -> PathBuf {
    let rel = skill
        .dir
        .strip_prefix(given)
        .expect("collect builds every skill dir under the root it walks");
    normalize(&root.join(rel))
}

fn check_listed(given: &Path, root: &Path, listed: &[PathBuf], skills: &[Skill]) -> Result<()> {
    // `collect` walks only `root`, so a skill under a listed path elsewhere
    // would load in Claude Code without being checked.
    if let Some(outside) = listed.iter().find(|p| !p.starts_with(root)) {
        bail!(
            "plugin.json lists {} under `skills`, which is outside {}; skillcheck \
             checks only skills under {}",
            outside.display(),
            root.display(),
            root.display()
        );
    }
    for skill in skills {
        let dir = located(given, root, skill);
        if listed.contains(&dir) {
            continue;
        }
        let parent = dir.parent().unwrap_or(&dir).to_path_buf();
        if parent != root && !listed.contains(&parent) {
            bail!(
                "skill {:?} is in {}, which plugin.json does not list under `skills`; \
                 Claude Code loads only {}/<name>, a listed directory, and <listed>/<name>",
                skill.name,
                parent.display(),
                root.display()
            );
        }
    }
    Ok(())
}

fn collect(dir: &Path, out: &mut Vec<Skill>) -> Result<()> {
    let mut entries: Vec<PathBuf> = std::fs::read_dir(dir)
        .with_context(|| format!("failed to read {}", dir.display()))?
        .map(|e| e.map(|e| e.path()))
        .collect::<std::io::Result<_>>()
        .with_context(|| format!("failed to read {}", dir.display()))?;
    entries.sort();
    for sub in entries.into_iter().filter(|p| p.is_dir()) {
        let manifest = sub.join("SKILL.md");
        if manifest.is_file() {
            let raw = std::fs::read_to_string(&manifest)
                .with_context(|| format!("failed to read {}", manifest.display()))?;
            out.push(
                parse_skill(&raw, &sub).with_context(|| format!("in {}", manifest.display()))?,
            );
            continue;
        }
        let before = out.len();
        collect(&sub, out)?;
        if out.len() == before {
            bail!(
                "{} holds no SKILL.md and no skill directories: a skill placed here \
                 would be loaded by nothing",
                sub.display()
            );
        }
    }
    Ok(())
}

fn parse_skill(raw: &str, dir: &Path) -> Result<Skill> {
    let (fm, body) = split_frontmatter(raw).context("missing YAML frontmatter")?;
    let meta: Frontmatter = serde_yaml::from_str(fm)
        .context("frontmatter must be valid YAML holding exactly `name` and `description`")?;
    validate_name(&meta.name)?;
    let dir_name = dir.file_name().and_then(|n| n.to_str()).unwrap_or_default();
    if meta.name != dir_name {
        bail!(
            "name {:?} differs from its directory {dir_name:?}; Claude Code falls back \
             to the directory name, so the two must agree",
            meta.name
        );
    }
    let description = meta.description.trim();
    if description.is_empty() {
        bail!("skill {:?} has an empty description", meta.name);
    }
    let chars = description.chars().count();
    if chars > MAX_DESCRIPTION_CHARS {
        bail!(
            "skill {:?} has a {chars}-character description, past the Agent Skills \
             limit of {MAX_DESCRIPTION_CHARS}",
            meta.name
        );
    }
    Ok(Skill {
        name: meta.name,
        description: description.to_owned(),
        body: body.trim_start_matches('\n').to_owned(),
        dir: dir.to_path_buf(),
    })
}

/// Splits `---\n...\n---\n` frontmatter from the body.
pub fn split_frontmatter(src: &str) -> Option<(&str, &str)> {
    let rest = src.strip_prefix("---")?;
    let rest = rest.strip_prefix('\n').unwrap_or(rest);
    let end = rest.find("\n---")?;
    let fm = &rest[..end];
    let after = &rest[end + 4..];
    let body = after.strip_prefix('\n').unwrap_or(after);
    Some((fm, body))
}

fn validate_name(name: &str) -> Result<()> {
    if name.is_empty() || name.len() > 64 {
        bail!("skill name must be 1-64 characters, got {}", name.len());
    }
    // Claude Code also accepts `_`. The Agent Skills specification, which pi
    // follows, does not, and pi warns on `_` and on a leading, trailing or
    // doubled hyphen.
    let charset = name
        .chars()
        .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '-');
    if !charset || name.starts_with('-') || name.ends_with('-') || name.contains("--") {
        bail!(
            "skill name {name:?} must use only [a-z0-9-], with no leading, trailing \
             or doubled hyphen"
        );
    }
    Ok(())
}

/// Every path a body names through `${CLAUDE_SKILL_DIR}`.
pub fn skill_dir_paths(body: &str) -> Vec<&str> {
    body.match_indices(SKILL_DIR_VAR)
        .map(|(at, _)| {
            let rest = &body[at + SKILL_DIR_VAR.len()..];
            let end = rest
                .find(|c: char| c.is_whitespace() || "`'\");,".contains(c))
                .unwrap_or(rest.len());
            rest[..end].trim_end_matches(['.', ':'])
        })
        .collect()
}

fn check_skill_dir_paths(given: &Path, root: &Path, repo: &Path, skill: &Skill) -> Result<()> {
    let dir = located(given, root, skill);
    // `<file>` and `<other>` in instructions about paths are placeholders.
    for rel in skill_dir_paths(&skill.body)
        .into_iter()
        .filter(|rel| !rel.contains('<'))
    {
        // Lexically, as a git install reads it. Each entry a `..` steps back
        // out of must exist; a file there is not refused, though the OS would
        // not resolve `file/..`.
        let mut full = dir.clone();
        for part in Path::new(rel).components() {
            match part {
                Component::CurDir => {}
                Component::ParentDir => {
                    if std::fs::symlink_metadata(&full).is_err() {
                        bail!(
                            "skill {:?} names ${{CLAUDE_SKILL_DIR}}/{rel}, and {} does not \
                             exist",
                            skill.name,
                            full.display()
                        );
                    }
                    full.pop();
                }
                other => full.push(other),
            }
        }
        if !full.exists() {
            bail!(
                "skill {:?} names ${{CLAUDE_SKILL_DIR}}/{rel}, which does not exist",
                skill.name
            );
        }
        if !full.starts_with(root) {
            bail!(
                "skill {:?} names ${{CLAUDE_SKILL_DIR}}/{rel}, which is outside {}",
                skill.name,
                root.display()
            );
        }
        // Following every link: where the file's bytes are, and where `..`
        // lands when the skill is loaded in place through its links.
        let context = || format!("in skill {:?}, ${{CLAUDE_SKILL_DIR}}/{rel}", skill.name);
        for followed in [follow(&full), follow(&dir.join(rel))] {
            let followed = followed.with_context(context)?;
            if !followed.exists() {
                bail!(
                    "skill {:?} names ${{CLAUDE_SKILL_DIR}}/{rel}, which does not exist \
                     when `..` is resolved through symlinks ({}); a plugin loaded in \
                     place reads it there",
                    skill.name,
                    followed.display()
                );
            }
            if !followed.starts_with(repo) {
                bail!(
                    "skill {:?} names ${{CLAUDE_SKILL_DIR}}/{rel}, which resolves to {}, \
                     outside the repository {}",
                    skill.name,
                    followed.display(),
                    repo.display()
                );
            }
        }
    }
    Ok(())
}

/// Every name `text` gives in backticks followed by `(beside this file)`,
/// `, beside this file` or ` beside this file`, the forms a reference file uses
/// for a sibling because
/// Claude Code substitutes `${CLAUDE_SKILL_DIR}` only in a `SKILL.md` body. The
/// phrase may break across lines.
pub fn beside_names(text: &str) -> Vec<String> {
    let flat = text.split_whitespace().collect::<Vec<_>>().join(" ");
    let mut names = Vec::new();
    for suffix in [
        "` (beside this file)",
        "`, beside this file",
        "` beside this file",
    ] {
        for (at, _) in flat.match_indices(suffix) {
            if let Some(open) = flat[..at].rfind('`') {
                names.push(flat[open + 1..at].to_owned());
            }
        }
    }
    names
}

fn check_beside_names(skill: &Skill) -> Result<()> {
    let refs = skill.dir.join("references");
    let Ok(entries) = std::fs::read_dir(&refs) else {
        return Ok(());
    };
    let mut files: Vec<PathBuf> = entries
        .filter_map(|e| e.ok().map(|e| e.path()))
        .filter(|p| p.extension().is_some_and(|e| e == "md"))
        .collect();
    files.sort();
    for file in files {
        let text = std::fs::read_to_string(&file)
            .with_context(|| format!("failed to read {}", file.display()))?;
        // `<file>` in instructions about naming is a placeholder.
        for name in beside_names(&text)
            .into_iter()
            .filter(|n| !n.contains(['<', '/', ' ']))
        {
            if !refs.join(&name).is_file() {
                bail!(
                    "{} names `{name}` as beside it, and {} has no such file",
                    file.display(),
                    refs.display()
                );
            }
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use tempfile::TempDir;

    fn write_skill(root: &Path, dir: &str, frontmatter: &str, body: &str) -> PathBuf {
        let path = root.join(dir);
        fs::create_dir_all(&path).unwrap();
        fs::write(
            path.join("SKILL.md"),
            format!("---\n{frontmatter}\n---\n\n{body}\n"),
        )
        .unwrap();
        path
    }

    fn ok_skill(root: &Path, name: &str, body: &str) -> PathBuf {
        write_skill(
            root,
            name,
            &format!("name: {name}\ndescription: Does a thing."),
            body,
        )
    }

    fn load_err(root: &Path) -> String {
        format!("{:#}", load(root, &[]).unwrap_err())
    }

    #[test]
    fn the_repository_skills_load() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("skills");
        let listed = listed_skill_dirs(&plugin_root(&root)).unwrap();
        let skills = load(&root, &listed).expect("skills/ passes the check");
        assert!(skills.iter().any(|s| s.name == "skill"));
    }

    /// The terms no tracked file may contain, read from the file named
    /// by `$CS_FORBIDDEN_TERMS`, else from `forbidden-terms.txt` at the
    /// repository root (git ignores it). The list belongs to whoever installs
    /// the plugin somewhere a term must not reach, so it is not committed here.
    /// One term per line; a line starting with `# ` and a blank line are
    /// skipped. `None` when neither the variable nor the default file exists;
    /// a variable naming a missing file panics, so a CI job whose term file did
    /// not arrive fails instead of passing.
    fn forbidden_terms() -> Option<(PathBuf, Vec<String>)> {
        let from_env = std::env::var_os("CS_FORBIDDEN_TERMS").map(PathBuf::from);
        let path = from_env
            .clone()
            .unwrap_or_else(|| Path::new(env!("CARGO_MANIFEST_DIR")).join("forbidden-terms.txt"));
        let text = match fs::read_to_string(&path) {
            Ok(text) => text,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound && from_env.is_none() => {
                return None
            }
            Err(e) => panic!("cannot read {}: {e}", path.display()),
        };
        let terms = text
            .lines()
            .map(str::trim)
            .filter(|l| !l.is_empty() && l != &"#" && !l.starts_with("# "))
            .map(str::to_owned)
            .collect();
        Some((path, terms))
    }

    /// Whether `line` contains `term`, compared ASCII-case-insensitively as a
    /// whole word. A word character is an ASCII letter or digit, and a `.`
    /// followed by one continues a word (`example.com`), so `_`, `-` and a
    /// sentence-ending `.` separate words. In `term`, `#` matches one ASCII
    /// digit, and a trailing `*` makes it a word prefix.
    fn contains_term(line: &str, term: &str) -> bool {
        let (pat, prefix) = match term.strip_suffix('*') {
            Some(p) => (p, true),
            None => (term, false),
        };
        let text = line.to_ascii_lowercase();
        let pat = pat.to_ascii_lowercase();
        let (t, p) = (text.as_bytes(), pat.as_bytes());
        if p.is_empty() || p.len() > t.len() {
            return false;
        }
        (0..=t.len() - p.len()).any(|i| {
            let matched = p.iter().zip(&t[i..i + p.len()]).all(|(pc, tc)| {
                if *pc == b'#' {
                    tc.is_ascii_digit()
                } else {
                    pc == tc
                }
            });
            let before = i.checked_sub(1).map(|j| t[j]);
            let continues = match t.get(i + p.len()) {
                Some(c) if c.is_ascii_alphanumeric() => true,
                Some(b'.') => t
                    .get(i + p.len() + 1)
                    .is_some_and(|c| c.is_ascii_alphanumeric()),
                _ => false,
            };
            matched && !before.is_some_and(|c| c.is_ascii_alphanumeric()) && (prefix || !continues)
        })
    }

    /// Every file `git ls-files` lists at the repository root; without git (a
    /// GitHub tarball), every file under it except `target/`, `.git/` and the
    /// term file.
    fn tracked_files() -> Vec<PathBuf> {
        let root = Path::new(env!("CARGO_MANIFEST_DIR"));
        let listed = std::process::Command::new("git")
            .args(["ls-files", "-z"])
            .current_dir(root)
            .output()
            .ok()
            .filter(|o| o.status.success());
        if let Some(out) = listed {
            return String::from_utf8_lossy(&out.stdout)
                .split('\0')
                .filter(|p| !p.is_empty())
                .map(|p| root.join(p))
                .collect();
        }
        let mut files = Vec::new();
        files_under(root, &mut files);
        files.retain(|f| {
            let rel = f.strip_prefix(root).unwrap_or(f);
            !rel.starts_with("target")
                && !rel.starts_with(".git")
                && rel != Path::new("forbidden-terms.txt")
        });
        files
    }

    fn files_under(dir: &Path, out: &mut Vec<PathBuf>) {
        for entry in fs::read_dir(dir).unwrap() {
            let path = entry.unwrap().path();
            if path.is_dir() {
                files_under(&path, out);
            } else {
                out.push(path);
            }
        }
    }

    #[test]
    fn skills_contain_no_forbidden_term() {
        let Some((path, terms)) = forbidden_terms() else {
            eprintln!("no forbidden-terms.txt and CS_FORBIDDEN_TERMS unset: nothing to check");
            return;
        };
        assert!(!terms.is_empty(), "{} lists no terms", path.display());
        let files = tracked_files();
        let mut hits = Vec::new();
        for file in &files {
            let text = fs::read_to_string(file).unwrap_or_else(|e| {
                panic!(
                    "{} is not UTF-8 text the check can read: {e}",
                    file.display()
                )
            });
            for (n, line) in text.lines().enumerate() {
                for term in terms.iter().filter(|t| contains_term(line, t)) {
                    hits.push(format!("{}:{}: {term:?}", file.display(), n + 1));
                }
            }
        }
        assert!(
            hits.is_empty(),
            "terms from {} in tracked files:\n{}",
            path.display(),
            hits.join("\n")
        );
    }

    #[test]
    fn the_term_check_matches_words_not_substrings() {
        assert!(contains_term("on the Shelf", "shelf"));
        assert!(contains_term("on the Shelf", "the shelf"));
        assert!(!contains_term("bookshelf and shelving", "shelf"));
        assert!(contains_term("SHELF_CI_REPO", "shelf"));
        assert!(contains_term("shelf-ci runs", "shelf"));
        assert!(contains_term("the end of the shelf.", "shelf"));
        assert!(!contains_term("shelf.example.com", "shelf"));
        assert!(contains_term("widget_vm and widgetctl", "widget*"));
        assert!(!contains_term("rewidgeted", "widget*"));
        assert!(contains_term("box00 and box19", "box##"));
        assert!(!contains_term("box123, abox01, box0", "box##"));
        for form in [
            "at `http://store`: a job",
            "(through the instance at http://store)",
            "<http://store>",
            "http://store, then",
            "the instance is http://store.",
        ] {
            assert!(contains_term(form, "//store"), "{form}");
        }
        assert!(!contains_term("https://store.example.com", "//store"));
        assert!(contains_term("at 10.9.0.0:8081", "10.9.0.0:8081"));
        assert!(contains_term("tags z9.metal", "z9.metal"));
    }

    #[test]
    fn a_valid_tree_loads_with_bodies() {
        let tmp = TempDir::new().unwrap();
        ok_skill(tmp.path(), "one", "Do the thing.");
        let skills = load(tmp.path(), &[]).unwrap();
        assert_eq!(skills.len(), 1);
        assert_eq!(skills[0].body, "Do the thing.\n");
    }

    #[test]
    fn a_listed_group_directory_loads_its_skills() {
        let tmp = TempDir::new().unwrap();
        ok_skill(&tmp.path().join("cluster"), "nested", "body");
        let listed = vec![tmp.path().join("cluster").canonicalize().unwrap()];
        let skills = load(tmp.path(), &listed).unwrap();
        assert!(skills.iter().any(|s| s.name == "nested"));
    }

    #[test]
    fn a_listed_skill_directory_loads() {
        let tmp = TempDir::new().unwrap();
        ok_skill(&tmp.path().join("cluster"), "direct", "body");
        let listed = vec![tmp.path().join("cluster/direct").canonicalize().unwrap()];
        load(tmp.path(), &listed).unwrap();
    }

    #[test]
    fn a_skill_two_levels_under_a_listed_group_is_an_error() {
        let tmp = TempDir::new().unwrap();
        ok_skill(&tmp.path().join("cluster/sub"), "deep", "body");
        let listed = vec![tmp.path().join("cluster").canonicalize().unwrap()];
        let err = format!("{:#}", load(tmp.path(), &listed).unwrap_err());
        assert!(err.contains("does not list under `skills`"));
    }

    #[test]
    fn a_listed_path_outside_the_root_is_an_error() {
        let tmp = TempDir::new().unwrap();
        let root = tmp.path().join("skills");
        ok_skill(&root, "flat", "body");
        ok_skill(&tmp.path().join("other"), "elsewhere", "body");
        let listed = vec![tmp.path().join("other").canonicalize().unwrap()];
        let err = format!("{:#}", load(&root, &listed).unwrap_err());
        assert!(err.contains("outside"));
    }

    #[test]
    fn plugin_root_is_the_parent_of_the_resolved_skills_dir() {
        let tmp = TempDir::new().unwrap();
        let plugin = tmp.path().canonicalize().unwrap();
        fs::create_dir_all(plugin.join("skills/group")).unwrap();
        assert_eq!(plugin_root(&plugin.join("skills")), plugin);
        assert_eq!(plugin_root(&plugin.join("skills/")), plugin);
        assert_eq!(plugin_root(&plugin.join("skills/.")), plugin);
        assert_eq!(plugin_root(&plugin.join("skills/group/..")), plugin);
        assert_eq!(plugin_root(Path::new("does-not-exist")), PathBuf::from("."));
    }

    #[test]
    fn a_group_listed_in_the_manifest_passes_from_any_skills_path() {
        let tmp = TempDir::new().unwrap();
        let plugin = tmp.path().canonicalize().unwrap();
        fs::create_dir_all(plugin.join(".claude-plugin")).unwrap();
        fs::write(
            plugin.join(".claude-plugin/plugin.json"),
            r#"{"name":"p","skills":["./skills/group"]}"#,
        )
        .unwrap();
        ok_skill(&plugin.join("skills"), "flat", "body");
        ok_skill(&plugin.join("skills/group"), "nested", "body");
        for skills in [plugin.join("skills"), plugin.join("skills/group/..")] {
            let listed = listed_skill_dirs(&plugin_root(&skills)).unwrap();
            assert_eq!(load(&skills, &listed).unwrap().len(), 2);
        }
    }

    #[test]
    fn a_skill_in_an_unlisted_group_is_an_error() {
        let tmp = TempDir::new().unwrap();
        ok_skill(tmp.path(), "flat", "body");
        ok_skill(&tmp.path().join("cluster"), "nested", "body");
        assert!(load_err(tmp.path()).contains("does not list under `skills`"));
    }

    /// The layout iopsystems/skills-mcp uses: `plugins/<p>/skills/<name>` is a
    /// relative symlink to a skill stored elsewhere in the repository. A git
    /// install copies the target into the symlink's place, so the skill is
    /// judged where it is listed.
    #[cfg(unix)]
    fn symlinked_skill(body: &str) -> (TempDir, PathBuf) {
        let tmp = TempDir::new().unwrap();
        fs::create_dir(tmp.path().join(".git")).unwrap();
        let store = ok_skill(&tmp.path().join("store/repository"), "linked", body);
        fs::create_dir_all(store.join("references")).unwrap();
        fs::write(store.join("references/x.md"), "x").unwrap();
        let skills = tmp.path().join("plugins/p/skills");
        ok_skill(&skills, "flat", "body");
        let flat_refs = skills.join("flat/references");
        fs::create_dir_all(&flat_refs).unwrap();
        fs::write(flat_refs.join("y.md"), "y").unwrap();
        std::os::unix::fs::symlink("../../../store/repository/linked", skills.join("linked"))
            .unwrap();
        (tmp, skills)
    }

    #[cfg(unix)]
    #[test]
    fn a_symlinked_skill_is_judged_where_it_is_listed() {
        let (_tmp, skills) = symlinked_skill("body");
        let listed = listed_skill_dirs(&plugin_root(&skills)).unwrap();
        assert_eq!(load(&skills, &listed).unwrap().len(), 2);
    }

    #[cfg(unix)]
    #[test]
    fn a_symlinked_skills_paths_resolve_where_it_is_listed() {
        // A git install reads `..` beside the symlink; loading in place may
        // read it beside the target. The path exists under both.
        let (tmp, skills) = symlinked_skill(
            "Read `${CLAUDE_SKILL_DIR}/references/x.md` and \
             `${CLAUDE_SKILL_DIR}/../flat/references/y.md`.",
        );
        let twin = tmp.path().join("store/repository/flat/references");
        fs::create_dir_all(&twin).unwrap();
        fs::write(twin.join("y.md"), "y").unwrap();
        load(&skills, &[]).unwrap();
    }

    #[cfg(unix)]
    #[test]
    fn a_symlinked_skills_dotdot_path_missing_beside_the_target_is_an_error() {
        // `../flat` exists beside the symlink, not beside its target, so a
        // plugin loaded in place from the checkout would not find it.
        let (_tmp, skills) = symlinked_skill("Read `${CLAUDE_SKILL_DIR}/../flat/references/y.md`.");
        assert!(load_err(&skills).contains("when `..` is resolved through symlinks"));
    }

    #[cfg(unix)]
    #[test]
    fn a_dotdot_through_a_linked_references_dir_names_the_resolved_path() {
        // The link is `references/`, not the skill directory.
        let tmp = TempDir::new().unwrap();
        fs::create_dir(tmp.path().join(".git")).unwrap();
        fs::create_dir_all(tmp.path().join("deep/x")).unwrap();
        let skills = tmp.path().join("skills");
        let dir = ok_skill(
            &skills,
            "a",
            "Read `${CLAUDE_SKILL_DIR}/references/../SKILL.md`.",
        );
        std::os::unix::fs::symlink("../../deep/x", dir.join("references")).unwrap();
        let err = load_err(&skills);
        assert!(
            err.contains("when `..` is resolved through symlinks"),
            "{err}"
        );
        assert!(err.contains("deep/SKILL.md"), "{err}");
    }

    #[cfg(unix)]
    #[test]
    fn a_symlink_loop_in_a_named_path_is_an_error() {
        let tmp = TempDir::new().unwrap();
        fs::create_dir(tmp.path().join(".git")).unwrap();
        let skills = tmp.path().join("skills");
        let dir = ok_skill(
            &skills,
            "a",
            "Read `${CLAUDE_SKILL_DIR}/references/l/../x.md`.",
        );
        fs::create_dir_all(dir.join("references")).unwrap();
        fs::write(dir.join("references/x.md"), "x").unwrap();
        std::os::unix::fs::symlink("l", dir.join("references/l")).unwrap();
        let err = load_err(&skills);
        assert!(err.contains("more than 40 symlinks"), "{err}");
    }

    /// The git-install reading: `../flat` beside the symlink is a link out of
    /// the repository, while `../flat` beside the target is an ordinary file.
    #[cfg(unix)]
    #[test]
    fn a_named_path_linking_out_beside_the_symlink_is_an_error() {
        let (tmp, skills) = symlinked_skill("Read `${CLAUDE_SKILL_DIR}/../flat/references/s.md`.");
        let twin = tmp.path().join("store/repository/flat/references");
        fs::create_dir_all(&twin).unwrap();
        fs::write(twin.join("s.md"), "s").unwrap();
        let away = TempDir::new().unwrap();
        fs::write(away.path().join("s.md"), "s").unwrap();
        // From plugins/p/skills/flat/references, six `..` reach the directory
        // holding both temp dirs.
        let away_name = away.path().file_name().unwrap().to_str().unwrap();
        std::os::unix::fs::symlink(
            format!("../../../../../../{away_name}/s.md"),
            skills.join("flat/references/s.md"),
        )
        .unwrap();
        assert!(skills.join("flat/references/s.md").is_file());
        let err = load_err(&skills);
        assert!(err.contains("outside the repository"), "{err}");
    }

    #[test]
    fn a_dotdot_after_a_missing_directory_is_an_error() {
        let tmp = TempDir::new().unwrap();
        ok_skill(
            tmp.path(),
            "a",
            "Read `${CLAUDE_SKILL_DIR}/nope/../SKILL.md`.",
        );
        let err = load_err(tmp.path());
        assert!(err.contains("nope"), "{err}");
        assert!(err.contains("does not exist"), "{err}");
    }

    /// A GitHub tarball, as a CI system builds from, has no `.git`; the
    /// marketplace manifest marks the root a git install clones.
    #[cfg(unix)]
    #[test]
    fn a_symlinked_skill_in_a_tree_without_git_resolves_within_the_marketplace() {
        let (tmp, skills) = symlinked_skill("body");
        fs::remove_dir(tmp.path().join(".git")).unwrap();
        assert!(load_err(&skills).contains("outside the repository"));
        fs::create_dir_all(tmp.path().join(".claude-plugin")).unwrap();
        fs::write(tmp.path().join(".claude-plugin/marketplace.json"), "{}").unwrap();
        load(&skills, &[]).unwrap();
    }

    /// In a git worktree `.git` is a file.
    #[cfg(unix)]
    #[test]
    fn a_symlinked_skill_in_a_worktree_resolves_within_it() {
        let (tmp, skills) = symlinked_skill("body");
        fs::remove_dir(tmp.path().join(".git")).unwrap();
        fs::write(tmp.path().join(".git"), "gitdir: /elsewhere\n").unwrap();
        load(&skills, &[]).unwrap();
    }

    /// A clone on another host has the link but not the absolute path.
    #[cfg(unix)]
    #[test]
    fn an_absolute_link_is_an_error() {
        let (tmp, skills) = symlinked_skill("body");
        let target = tmp
            .path()
            .canonicalize()
            .unwrap()
            .join("store/repository/linked");
        fs::remove_file(skills.join("linked")).unwrap();
        std::os::unix::fs::symlink(&target, skills.join("linked")).unwrap();
        assert!(load_err(&skills).contains("absolute symlink"));
    }

    #[cfg(unix)]
    #[test]
    fn an_absolute_link_inside_a_named_path_is_an_error() {
        let (tmp, skills) = symlinked_skill("Read `${CLAUDE_SKILL_DIR}/../flat/references/y.md`.");
        let twin = tmp.path().join("store/repository/flat");
        fs::create_dir_all(&twin).unwrap();
        let refs = skills.join("flat/references").canonicalize().unwrap();
        std::os::unix::fs::symlink(&refs, twin.join("references")).unwrap();
        assert!(load_err(&skills).contains("absolute symlink"));
    }

    #[cfg(unix)]
    #[test]
    fn a_reference_linking_out_of_the_repository_is_an_error() {
        let tmp = TempDir::new().unwrap();
        let repo = tmp.path().join("repo");
        fs::create_dir_all(repo.join(".git")).unwrap();
        fs::write(tmp.path().join("secret.md"), "x").unwrap();
        let skills = repo.join("skills");
        let dir = ok_skill(
            &skills,
            "leak",
            "Read `${CLAUDE_SKILL_DIR}/references/s.md`.",
        );
        fs::create_dir_all(dir.join("references")).unwrap();
        std::os::unix::fs::symlink("../../../../secret.md", dir.join("references/s.md")).unwrap();
        assert!(load_err(&skills).contains("outside the repository"));
        // A references/ directory that is itself a link out.
        fs::remove_dir_all(dir.join("references")).unwrap();
        let outside = tmp.path().join("outside");
        fs::create_dir_all(&outside).unwrap();
        fs::write(outside.join("s.md"), "x").unwrap();
        std::os::unix::fs::symlink("../../../outside", dir.join("references")).unwrap();
        assert!(load_err(&skills).contains("outside the repository"));
        // An absolute link out is refused for being absolute.
        fs::remove_file(dir.join("references")).unwrap();
        std::os::unix::fs::symlink(&outside, dir.join("references")).unwrap();
        assert!(load_err(&skills).contains("absolute symlink"));
    }

    #[cfg(unix)]
    #[test]
    fn a_skill_linking_out_of_the_repository_is_an_error() {
        let tmp = TempDir::new().unwrap();
        let repo = tmp.path().join("repo");
        fs::create_dir_all(repo.join(".git")).unwrap();
        ok_skill(tmp.path(), "away", "body");
        let skills = repo.join("skills");
        fs::create_dir_all(&skills).unwrap();
        std::os::unix::fs::symlink("../../away", skills.join("away")).unwrap();
        assert!(load_err(&skills).contains("outside the repository"));
    }

    #[cfg(unix)]
    #[test]
    fn a_symlinked_skill_dir_path_outside_the_root_is_an_error() {
        // From the target, `../..` is `store`, which has no secret.txt; from the
        // listed place it is the plugin root, above `skills/`.
        let (tmp, skills) = symlinked_skill("Read `${CLAUDE_SKILL_DIR}/../../secret.txt`.");
        fs::write(tmp.path().join("plugins/p/secret.txt"), "x").unwrap();
        assert!(load_err(&skills).contains("outside"));
    }

    #[test]
    fn listed_skill_dirs_reads_a_path_or_a_list() {
        let tmp = TempDir::new().unwrap();
        fs::create_dir_all(tmp.path().join(".claude-plugin")).unwrap();
        fs::create_dir_all(tmp.path().join("skills/a")).unwrap();
        fs::create_dir_all(tmp.path().join("skills/b")).unwrap();
        let manifest = tmp.path().join(".claude-plugin/plugin.json");
        assert!(listed_skill_dirs(tmp.path()).unwrap().is_empty());
        fs::write(&manifest, r#"{"name":"p"}"#).unwrap();
        assert!(listed_skill_dirs(tmp.path()).unwrap().is_empty());
        fs::write(&manifest, r#"{"name":"p","skills":"./skills/a"}"#).unwrap();
        assert_eq!(listed_skill_dirs(tmp.path()).unwrap().len(), 1);
        fs::write(
            &manifest,
            r#"{"name":"p","skills":["./skills/a","./skills/b"]}"#,
        )
        .unwrap();
        assert_eq!(listed_skill_dirs(tmp.path()).unwrap().len(), 2);
        fs::write(&manifest, r#"{"name":"p","skills":["./skills/gone"]}"#).unwrap();
        assert!(listed_skill_dirs(tmp.path()).is_err());
    }

    #[test]
    fn two_skills_with_one_name_in_different_groups_is_an_error() {
        let tmp = TempDir::new().unwrap();
        ok_skill(&tmp.path().join("a"), "dup", "a");
        ok_skill(&tmp.path().join("b"), "dup", "b");
        assert!(load_err(tmp.path()).contains("dup"));
    }

    #[test]
    fn frontmatter_that_is_not_yaml_is_an_error() {
        let tmp = TempDir::new().unwrap();
        write_skill(
            tmp.path(),
            "colon",
            "name: colon\ndescription: runs: twice: here",
            "b",
        );
        assert!(load_err(tmp.path()).contains("must be valid YAML"));
    }

    #[test]
    fn an_unknown_frontmatter_key_is_an_error() {
        let tmp = TempDir::new().unwrap();
        write_skill(
            tmp.path(),
            "extra",
            "name: extra\ndescription: x\nwhen-to-use: y",
            "b",
        );
        assert!(load_err(tmp.path()).contains("must be valid YAML"));
    }

    #[test]
    fn missing_frontmatter_is_an_error() {
        let tmp = TempDir::new().unwrap();
        fs::create_dir_all(tmp.path().join("bare")).unwrap();
        fs::write(tmp.path().join("bare/SKILL.md"), "just a body\n").unwrap();
        assert!(load_err(tmp.path()).contains("frontmatter"));
    }

    #[test]
    fn a_bad_name_is_an_error() {
        let tmp = TempDir::new().unwrap();
        write_skill(tmp.path(), "bad", "name: Not Valid\ndescription: x", "b");
        assert!(load_err(tmp.path()).contains("[a-z0-9-]"));
    }

    #[test]
    fn a_name_outside_the_agent_skills_spec_is_an_error() {
        for name in ["under_score", "-lead", "trail-", "double--hyphen"] {
            let tmp = TempDir::new().unwrap();
            write_skill(
                tmp.path(),
                name,
                &format!("name: {name}\ndescription: x"),
                "b",
            );
            assert!(load_err(tmp.path()).contains("[a-z0-9-]"), "{name} passed");
        }
    }

    #[test]
    fn a_name_that_differs_from_its_directory_is_an_error() {
        let tmp = TempDir::new().unwrap();
        write_skill(tmp.path(), "dir-name", "name: other\ndescription: x", "b");
        assert!(load_err(tmp.path()).contains("differs from its directory"));
    }

    #[test]
    fn an_empty_description_is_an_error() {
        let tmp = TempDir::new().unwrap();
        write_skill(tmp.path(), "blank", "name: blank\ndescription: \"  \"", "b");
        assert!(load_err(tmp.path()).contains("empty description"));
    }

    #[test]
    fn a_description_over_the_cap_is_an_error() {
        let tmp = TempDir::new().unwrap();
        // The Agent Skills limit, written out so a change to the constant fails.
        let long = "x".repeat(1025);
        write_skill(
            tmp.path(),
            "long",
            &format!("name: long\ndescription: {long}"),
            "b",
        );
        assert!(load_err(tmp.path()).contains("1025-character"));
    }

    #[test]
    fn a_description_at_the_cap_passes() {
        let tmp = TempDir::new().unwrap();
        let long = "x".repeat(1024);
        write_skill(
            tmp.path(),
            "long",
            &format!("name: long\ndescription: {long}"),
            "b",
        );
        assert!(load(tmp.path(), &[]).is_ok());
    }

    #[test]
    fn a_directory_with_no_skill_is_an_error() {
        let tmp = TempDir::new().unwrap();
        ok_skill(tmp.path(), "real", "b");
        fs::create_dir_all(tmp.path().join("misfiled/empty")).unwrap();
        assert!(load_err(tmp.path()).contains("holds no SKILL.md"));
    }

    #[test]
    fn a_root_that_is_not_a_directory_is_an_error() {
        let tmp = TempDir::new().unwrap();
        let file = tmp.path().join("not-a-dir");
        fs::write(&file, "x").unwrap();
        assert!(load(&file, &[]).is_err());
    }

    #[test]
    fn a_skill_dir_path_to_an_existing_file_passes() {
        let tmp = TempDir::new().unwrap();
        let dir = ok_skill(
            tmp.path(),
            "refs",
            "Read `${CLAUDE_SKILL_DIR}/references/table.md`.\n\
             Run `bash ${CLAUDE_SKILL_DIR}/references/run.sh --flag`.",
        );
        fs::create_dir_all(dir.join("references")).unwrap();
        fs::write(dir.join("references/table.md"), "t").unwrap();
        fs::write(dir.join("references/run.sh"), "s").unwrap();
        load(tmp.path(), &[]).unwrap();
    }

    #[test]
    fn a_skill_dir_path_to_a_missing_file_is_an_error() {
        let tmp = TempDir::new().unwrap();
        ok_skill(
            tmp.path(),
            "refs",
            "Read `${CLAUDE_SKILL_DIR}/references/gone.md`.",
        );
        assert!(load_err(tmp.path()).contains("references/gone.md"));
    }

    #[test]
    fn a_placeholder_skill_dir_path_is_not_checked() {
        let tmp = TempDir::new().unwrap();
        ok_skill(
            tmp.path(),
            "docs",
            "Name each file as `${CLAUDE_SKILL_DIR}/references/<file>`.",
        );
        load(tmp.path(), &[]).unwrap();
    }

    #[test]
    fn a_skill_dir_path_into_a_sibling_skill_passes() {
        let tmp = TempDir::new().unwrap();
        let other = ok_skill(tmp.path(), "other", "b");
        fs::create_dir_all(other.join("references")).unwrap();
        fs::write(other.join("references/x.md"), "x").unwrap();
        ok_skill(
            tmp.path(),
            "user",
            "See `${CLAUDE_SKILL_DIR}/../other/references/x.md`.",
        );
        load(tmp.path(), &[]).unwrap();
    }

    #[test]
    fn a_skill_dir_path_outside_the_root_is_an_error() {
        let tmp = TempDir::new().unwrap();
        let root = tmp.path().join("skills");
        fs::create_dir_all(&root).unwrap();
        fs::write(tmp.path().join("secret.txt"), "x").unwrap();
        ok_skill(
            &root,
            "escape",
            "Read `${CLAUDE_SKILL_DIR}/../../secret.txt`.",
        );
        assert!(load_err(&root).contains("outside"));
    }

    fn write_reference(skill: &Path, name: &str, text: &str) {
        let refs = skill.join("references");
        fs::create_dir_all(&refs).unwrap();
        fs::write(refs.join(name), text).unwrap();
    }

    #[test]
    fn a_beside_name_that_exists_passes() {
        let tmp = TempDir::new().unwrap();
        let dir = ok_skill(tmp.path(), "a", "Body.");
        write_reference(
            &dir,
            "x.md",
            "See `y.md` (beside this file), and `y.md`, beside this file.",
        );
        write_reference(&dir, "y.md", "Y.");
        load(tmp.path(), &[]).unwrap();
    }

    #[test]
    fn a_beside_name_that_is_missing_is_an_error() {
        let tmp = TempDir::new().unwrap();
        let dir = ok_skill(tmp.path(), "a", "Body.");
        write_reference(&dir, "x.md", "See `gone.md` (beside this file).");
        let err = load_err(tmp.path());
        assert!(err.contains("`gone.md`"), "{err}");
    }

    #[test]
    fn a_beside_name_split_across_lines_is_checked() {
        let tmp = TempDir::new().unwrap();
        let dir = ok_skill(tmp.path(), "a", "Body.");
        write_reference(&dir, "x.md", "See `gone.md`, beside\nthis file.");
        let err = load_err(tmp.path());
        assert!(err.contains("`gone.md`"), "{err}");
    }

    #[test]
    fn a_beside_name_without_punctuation_is_checked() {
        let tmp = TempDir::new().unwrap();
        let dir = ok_skill(tmp.path(), "a", "Body.");
        write_reference(&dir, "x.md", "`gone.rs` beside this file is a model.");
        let err = load_err(tmp.path());
        assert!(err.contains("`gone.rs`"), "{err}");
    }

    #[test]
    fn a_placeholder_beside_name_is_not_checked() {
        let tmp = TempDir::new().unwrap();
        let dir = ok_skill(tmp.path(), "a", "Body.");
        write_reference(
            &dir,
            "x.md",
            "Name a sibling as `<file>`, beside this file.",
        );
        load(tmp.path(), &[]).unwrap();
    }

    #[test]
    fn skill_dir_paths_stop_at_delimiters() {
        let body = "`${CLAUDE_SKILL_DIR}/a.md`, H=${CLAUDE_SKILL_DIR}/b.py; \
                    run ${CLAUDE_SKILL_DIR}/c.sh --x (${CLAUDE_SKILL_DIR}/d.md).";
        assert_eq!(skill_dir_paths(body), vec!["a.md", "b.py", "c.sh", "d.md"]);
    }
}
