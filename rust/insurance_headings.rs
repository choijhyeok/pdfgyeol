//! Classify insurance headings and resolve table owners from existing line claims.

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString, PyTuple};

const BARE: u8 = 1;
const NUMBERED: u8 = 2;
const BRACKETED: u8 = 3;
const FIRST_OUTLINE: u8 = 4;
const STATUTE: u8 = 8;
const OPEN: [char; 5] = ['(', '（', '[', '【', '〔'];

fn space(ch: char) -> bool {
    ch.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&ch)
}

fn decimal(text: &str) -> Option<(u16, &str)> {
    let digits = text.bytes().take(5).take_while(u8::is_ascii_digit).count();
    if !(1..=4).contains(&digits) {
        return None;
    }
    Some((text[..digits].parse().ok()?, &text[digits..]))
}

fn heading_prefix(text: &str) -> Option<(u16, u16, u8, usize)> {
    let (number, sub, rest, kind) = if let Some(text) = text.strip_prefix('제') {
        let (number, rest) = decimal(text.trim_start_matches(space))?;
        let rest = rest.trim_start_matches(space);
        if let Some(rank) = ['편', '장', '절', '관'].iter().position(|&marker| {
            rest.strip_prefix(marker).is_some_and(|tail| {
                let title = tail.trim_start_matches(space);
                tail.is_empty() || (!title.is_empty() && !title.contains('\n'))
            })
        }) {
            return Some((number, 0, FIRST_OUTLINE + rank as u8, 0));
        }
        let transit = rest.strip_prefix('조')?;
        let (sub, rest) = transit
            .trim_start_matches(space)
            .strip_prefix('의')
            .and_then(|s| decimal(s.trim_start_matches(space)))
            .unwrap_or((0, transit));
        let tail = rest.trim_start_matches(space);
        let kind = if tail.starts_with(OPEN) {
            BRACKETED
        } else if tail.len() < rest.len() && !tail.is_empty() {
            BARE
        } else {
            return None;
        };
        (number, sub, tail, kind)
    } else {
        if text.starts_with(['[', '【', '〔']) {
            let mut chars = text.chars();
            chars.next();
            let inside = chars.as_str().strip_suffix([']', '】', '〕'])?;
            if inside.contains('\n') {
                return None;
            }
            return ["법", "법률", "령", "규정", "규칙", "조례"]
                .iter()
                .filter_map(|&suffix| inside.strip_suffix(suffix))
                .any(|title| (1..=70).contains(&title.chars().count()))
                .then_some((0, 0, STATUTE, 0));
        }
        let (number, rest) = decimal(text)?;
        let tail = rest.strip_prefix('.')?.trim_start_matches(space);
        if !tail.starts_with(OPEN) {
            return None;
        }
        (number, 0, tail, NUMBERED)
    };
    (number != 0 || kind == BRACKETED).then(|| {
        (
            number,
            sub,
            kind,
            text[..text.len() - rest.len()].chars().count(),
        )
    })
}

type Heading = (usize, u16, u16, u8, usize);

#[pyfunction]
pub(crate) fn insurance_heading_prefixes(lines: &Bound<'_, PyList>) -> Option<Vec<Heading>> {
    let mut candidates = Vec::new();
    for (index, line) in lines.iter().enumerate() {
        let text = line.cast_exact::<PyString>().ok()?.to_str().ok()?;
        if let Some((number, sub, kind, tail)) = heading_prefix(text) {
            candidates.push((index, number, sub, kind, tail));
        }
    }
    Some(candidates)
}

fn unique_owner(lines: &Bound<'_, PyTuple>, owners: &Bound<'_, PyDict>) -> PyResult<Option<usize>> {
    let mut owner = None;
    for line in lines.iter() {
        let Some(claim) = owners.get_item(line)? else {
            return Ok(None);
        };
        let claim = claim.extract::<usize>()?;
        if owner.is_some_and(|owner| owner != claim) {
            return Ok(None);
        }
        owner = Some(claim);
    }
    Ok(owner)
}

#[pyfunction]
pub(crate) fn insurance_table_owners(
    tables: &Bound<'_, PyList>,
    owners: &Bound<'_, PyDict>,
) -> PyResult<Vec<Option<usize>>> {
    tables
        .iter()
        .map(|lines| unique_owner(lines.cast::<PyTuple>()?, owners))
        .collect()
}
