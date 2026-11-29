//! Bounded classic xref decoding for the local file extraction path.

use std::collections::hash_map::Entry;
use std::collections::HashMap;

use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyInt, PyString, PyTuple};

const MAX_TABLE_BYTES: usize = 512 * 1024;
const MAX_ROWS: usize = 32_768;

/// Only the audited, already initialized instances are passed by the
/// bridge. Access their storage without invoking Python attribute hooks.
#[pyfunction]
pub(crate) fn classic_instance_fields<'py>(
    py: Python<'py>,
    instance: &Bound<'py, PyAny>,
) -> Option<Bound<'py, PyDict>> {
    // SAFETY: instance is a live Python object; GenericGetDict returns a
    // new reference or sets an exception. Its closure argument is unused.
    let result = unsafe {
        Bound::from_owned_ptr_or_err(
            py,
            pyo3::ffi::PyObject_GenericGetDict(instance.as_ptr(), std::ptr::null_mut()),
        )
    };
    let fields = result.ok()?.cast_into_exact::<PyDict>().ok()?;
    if fields.len() > 64
        || !fields
            .iter()
            .all(|(key, _)| key.is_exact_instance_of::<PyString>())
    {
        return None;
    }
    Some(fields)
}

fn whitespace(b: u8) -> bool {
    matches!(b, b' ' | b'\t' | b'\n' | b'\r' | 0x0b | 0x0c)
}

fn trim(mut data: &[u8]) -> &[u8] {
    while data.first().is_some_and(|b| whitespace(*b)) {
        data = &data[1..];
    }
    while data.last().is_some_and(|b| whitespace(*b)) {
        data = &data[..data.len() - 1];
    }
    data
}

fn uint(data: &[u8]) -> Option<u64> {
    let digits = data.strip_prefix(b"+").unwrap_or(data);
    if digits.is_empty() || digits.len() > 20 {
        return None;
    }
    digits.iter().try_fold(0_u64, |value, &byte| {
        if !byte.is_ascii_digit() {
            return None;
        }
        value.checked_mul(10)?.checked_add(u64::from(byte - b'0'))
    })
}

/// The caller already has the last file block from hashing. Unsupported
/// footer placement leaves the initialized document entirely to stock.
#[pyfunction]
pub(crate) fn classic_startxref(tail: &[u8]) -> Option<u64> {
    let mut prior = &b""[..];
    for line in tail.rsplit(|b| matches!(*b, b'\r' | b'\n')) {
        let line = trim(line);
        if line == b"startxref" {
            let offset = uint(prior)?;
            return (offset > 0 && offset < 1 << 31).then_some(offset);
        }
        if !line.is_empty() {
            prior = line;
        }
    }
    None
}

#[derive(Clone, Copy)]
struct Record {
    objid: u64,
    offset: u64,
    generation: u16,
}

struct Table {
    // Stock keeps the first insertion position on overwrite. A free entry
    // does not erase a prior in-use entry within this same revision.
    records: Vec<Record>,
    subsections: usize,
    rows: usize,
    free: usize,
    trailer: usize,
}

struct Rows<'a> {
    data: &'a [u8],
    pos: usize,
}

impl<'a> Rows<'a> {
    fn line(&mut self) -> Option<&'a [u8]> {
        let start = self.pos;
        let rest = &self.data[start..];
        let end = rest.iter().position(|b| matches!(*b, b'\r' | b'\n'))?;
        self.pos = start + end + 1;
        if rest[end] == b'\r' && self.data.get(self.pos) == Some(&b'\n') {
            self.pos += 1;
        }
        Some(trim(&rest[..end]))
    }
}

fn read_table(data: &[u8], capacity: usize) -> Option<Table> {
    let mut lines = Rows { data, pos: 0 };
    if lines.line()? != b"xref" {
        return None;
    }
    let mut table = Table {
        records: Vec::with_capacity(capacity),
        subsections: 0,
        rows: 0,
        free: 0,
        trailer: 0,
    };
    let mut indexes: HashMap<u64, usize> = HashMap::with_capacity(capacity);
    loop {
        let line_start = lines.pos;
        let line = lines.line()?;
        if line.is_empty() {
            continue;
        }
        if line == b"trailer"
            || line
                .strip_prefix(b"trailer")
                .is_some_and(|tail| tail.first().is_some_and(|b| whitespace(*b) || *b == b'<'))
        {
            table.trailer = line_start;
            return (table.subsections > 0).then_some(table);
        }
        let mut fields = line.split(|b| *b == b' ');
        let first = uint(fields.next()?)?;
        let count = usize::try_from(uint(fields.next()?)?).ok()?;
        if fields.next().is_some() || count > MAX_ROWS - table.rows {
            return None;
        }
        table.subsections += 1;
        table.rows += count;
        for index in 0..count {
            let objid = first.checked_add(index as u64)?;
            let mut fields = lines.line()?.split(|b| *b == b' ');
            let offset = uint(fields.next()?)?;
            let generation = u16::try_from(uint(fields.next()?)?).ok()?;
            let usage = fields.next()?;
            if fields.next().is_some() || offset >= 1 << 63 {
                return None;
            }
            match usage {
                b"n" => {
                    let record = Record {
                        objid,
                        offset,
                        generation,
                    };
                    match indexes.entry(objid) {
                        Entry::Occupied(entry) => table.records[*entry.get()] = record,
                        Entry::Vacant(entry) => {
                            entry.insert(table.records.len());
                            table.records.push(record);
                        }
                    }
                }
                b"f" => table.free += 1,
                _ => return None,
            }
        }
    }
}

fn integer(value: &Bound<'_, PyAny>) -> Option<u64> {
    value.cast_exact::<PyInt>().ok()?.extract().ok()
}

type ClassicResult<'py> = (Bound<'py, PyDict>, usize, usize, usize, usize);

/// Parse physical rows and prepare the actual offset mapping, conditional
/// on the live stock loader having produced the same ordered entries. The
/// input mapping and interpreter are read-only here. No Python callbacks
/// are used for row conversion or comparison.
fn prepare_classic_xref<'py>(
    py: Python<'py>,
    data: &[u8],
    stock: &Bound<'py, PyDict>,
) -> PyResult<Option<ClassicResult<'py>>> {
    if data.len() > MAX_TABLE_BYTES
        || !stock.is_exact_instance_of::<PyDict>()
        || stock.len() > MAX_ROWS
    {
        return Ok(None);
    }
    let Some(table) = read_table(data, stock.len()) else {
        return Ok(None);
    };
    if table.records.len() != stock.len() {
        return Ok(None);
    }
    let result = PyDict::new(py);
    for ((objid, position), record) in stock.iter().zip(table.records) {
        let Ok(fields) = position.cast_exact::<PyTuple>() else {
            return Ok(None);
        };
        if fields.len() != 3 || integer(&objid) != Some(record.objid) {
            return Ok(None);
        }
        let offset = fields.get_borrowed_item(1)?;
        let generation = fields.get_borrowed_item(2)?;
        if !fields.get_borrowed_item(0)?.is_none()
            || integer(&offset) != Some(record.offset)
            || integer(&generation) != Some(u64::from(record.generation))
        {
            return Ok(None);
        }
        // Retained entry tuples remain valid for clients that held on to
        // them during the stock callbacks. Use the parsed record for the
        // usual private entry; retain its Python integer identities.
        if position.as_unbound().get_refcnt(py) == 2 {
            result.set_item(objid, (py.None(), offset, generation))?;
        } else {
            result.set_item(objid, position)?;
        }
    }
    Ok(Some((
        result,
        table.subsections,
        table.rows,
        table.free,
        table.trailer,
    )))
}

type ClassicStats = (usize, usize, usize, usize);

/// Commit only after the entire revision chain is eligible. The GIL stays
/// held through validation and the updates to the existing, exact dicts.
#[pyfunction]
pub(crate) fn accept_classic_xrefs<'py>(
    py: Python<'py>,
    revisions: Vec<(Bound<'py, PyBytes>, Bound<'py, PyDict>)>,
) -> PyResult<Option<Vec<ClassicStats>>> {
    const MAX_REVISIONS: usize = 16;
    if revisions.is_empty()
        || revisions.len() > MAX_REVISIONS
        || revisions
            .iter()
            .map(|(data, _)| data.as_bytes().len())
            .sum::<usize>()
            > 2 * MAX_TABLE_BYTES
    {
        return Ok(None);
    }
    let mut replacements = Vec::with_capacity(revisions.len());
    let mut stats = Vec::with_capacity(revisions.len());
    for (data, offsets) in revisions {
        let Some((parsed, subsections, rows, free, trailer)) =
            prepare_classic_xref(py, data.as_bytes(), &offsets)?
        else {
            return Ok(None);
        };
        replacements.push((offsets, parsed));
        stats.push((subsections, rows, free, trailer));
    }
    for (offsets, parsed) in replacements {
        offsets.update(parsed.as_mapping())?;
    }
    Ok(Some(stats))
}
