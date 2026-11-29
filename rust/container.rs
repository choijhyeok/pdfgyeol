//! Lazy lookups over the filter-decoded xref and ObjStm bytes.

use std::collections::HashSet;
use std::str;

use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyString};

use crate::{delimiter, nibble, white, Number, MAX_DEPTH, PDFMINER_BUFFER_BYTES};

const MAX_XREF_BYTES: usize = 2 * 1024 * 1024;
const MAX_RANGES: usize = 256;
const MAX_MEMBERS: usize = 4096;
const MAX_MEMBER_BYTES: usize = 64 * 1024;
const MAX_VALUE_TOKENS: usize = 8192;
const MAX_DIRECT_BYTES: usize = 4096;

struct Range {
    first: u32,
    count: u32,
    row: usize,
}

#[pyclass(frozen, module = "pdfgyeol._native")]
pub(crate) struct BinaryXRef {
    data: Py<PyBytes>,
    widths: [usize; 3],
    stride: usize,
    ranges: Vec<Range>,
}

fn field(bytes: &[u8], default: u64) -> u64 {
    if bytes.is_empty() {
        return default;
    }
    bytes.iter().fold(0, |v, &b| (v << 8) | u64::from(b))
}

#[pymethods]
impl BinaryXRef {
    fn position(&self, py: Python<'_>, id: u32) -> Option<(Option<u64>, u64, u64)> {
        let range = self
            .ranges
            .iter()
            .find(|range| id >= range.first && id - range.first < range.count)?;
        let start = (range.row + (id - range.first) as usize) * self.stride;
        let record = &self.data.bind(py).as_bytes()[start..start + self.stride];
        let [kind, pos, _] = self.widths;
        match field(&record[..kind], 1) {
            1 => Some((
                None,
                field(&record[kind..kind + pos], 0),
                field(&record[kind + pos..], 0),
            )),
            2 => Some((
                Some(field(&record[kind..kind + pos], 0)),
                field(&record[kind + pos..], 0),
                0,
            )),
            _ => None,
        }
    }
}

#[pyfunction]
pub(crate) fn index_binary_xref(
    data: Bound<'_, PyBytes>,
    widths: [usize; 3],
    sections: Vec<(u32, u32)>,
) -> Option<BinaryXRef> {
    if !data.is_exact_instance_of::<PyBytes>()
        || data.as_bytes().len() > MAX_XREF_BYTES
        || sections.len() > MAX_RANGES
        || widths.iter().any(|&width| width > 8)
    {
        return None;
    }
    let stride = widths.iter().sum::<usize>();
    if stride == 0 {
        return None;
    }
    let mut row = 0_usize;
    let mut ranges = Vec::with_capacity(sections.len());
    for (first, count) in sections {
        first.checked_add(count)?;
        ranges.push(Range { first, count, row });
        row = row.checked_add(count as usize)?;
    }
    if row.checked_mul(stride)? != data.as_bytes().len() {
        return None;
    }
    Some(BinaryXRef {
        data: data.unbind(),
        widths,
        stride,
        ranges,
    })
}

#[pyclass(frozen, module = "pdfgyeol._native")]
pub(crate) struct ObjectStream {
    data: Py<PyBytes>,
    members: Vec<(u32, usize)>,
}

#[pyfunction]
pub(crate) fn index_object_stream(
    data: Bound<'_, PyBytes>,
    count: usize,
    first: usize,
) -> Option<ObjectStream> {
    let bytes = data.as_bytes();
    if !data.is_exact_instance_of::<PyBytes>()
        || !(1..=MAX_MEMBERS).contains(&count)
        || bytes.len() > MAX_XREF_BYTES
        || first >= bytes.len()
        || first > MAX_MEMBER_BYTES
        // pdfminer can retain a NUL in a name. Leave the entire decoded
        // stream on that parser before creating a native member plan.
        || bytes.contains(&0)
    {
        return None;
    }
    let header = &bytes[..first];
    // /First is the first object's byte, so the descriptor must terminate
    // with whitespace and contain exactly N numeric pairs.
    if !header.last().is_some_and(|byte| white(*byte)) {
        return None;
    }
    let mut tokens = header
        .split(|byte| white(*byte) || *byte == 0)
        .filter(|token| !token.is_empty());
    let mut members = Vec::with_capacity(count);
    let mut ids = HashSet::with_capacity(count);
    for _ in 0..count {
        let id = unsigned(tokens.next()?)?;
        let offset = first.checked_add(unsigned(tokens.next()?)? as usize)?;
        if id == 0
            || !ids.insert(id)
            || offset >= bytes.len()
            || members
                .last()
                .map_or(offset != first, |&(_, prior)| offset <= prior)
        {
            return None;
        }
        members.push((id, offset));
    }
    if tokens.next().is_some() {
        return None;
    }
    Some(ObjectStream {
        data: data.unbind(),
        members,
    })
}

fn unsigned(data: &[u8]) -> Option<u32> {
    let data = data.strip_prefix(b"+").unwrap_or(data);
    if data.is_empty() || data.len() > 10 {
        return None;
    }
    data.iter().try_fold(0_u32, |v, &byte| {
        if !byte.is_ascii_digit() {
            return None;
        }
        v.checked_mul(10)?.checked_add(u32::from(byte - b'0'))
    })
}

enum Value<'a> {
    Number(Number),
    Boolean(bool),
    Null,
    Name(&'a str),
    Ref(u32),
    Bytes(Vec<u8>),
    Array(Vec<Value<'a>>),
    Dictionary(Vec<(&'a str, Value<'a>)>),
}

#[derive(Clone, Copy)]
struct Member<'a> {
    data: &'a [u8],
    end: usize,
    budget: usize,
    allow_null: bool,
}

impl<'a> Member<'a> {
    fn skip(&mut self) {
        loop {
            let space = self
                .data
                .iter()
                .take_while(|&&b| white(b) || b == 0)
                .count();
            self.data = &self.data[space..];
            if self.data.first() != Some(&b'%') {
                break;
            }
            let end = self
                .data
                .iter()
                .position(|b| matches!(b, b'\r' | b'\n'))
                .unwrap_or(self.data.len());
            self.data = &self.data[end..];
        }
    }

    fn take(&mut self, prefix: &[u8]) -> bool {
        if let Some(rest) = self.data.strip_prefix(prefix) {
            self.data = rest;
            true
        } else {
            false
        }
    }

    fn lexeme(&mut self) -> Option<&'a [u8]> {
        let end = self
            .data
            .iter()
            .position(|&b| delimiter(b) || b == 0)
            .unwrap_or(self.data.len());
        let (token, rest) = self.data.split_at(end);
        self.data = rest;
        (!token.is_empty()).then_some(token)
    }

    fn name(&mut self) -> Option<&'a str> {
        if !self.take(b"/") {
            return None;
        }
        let token = self.lexeme()?;
        if self.data.starts_with(b"#") {
            return None;
        }
        str::from_utf8(token).ok()
    }

    fn number(&mut self, depth: usize) -> Option<Value<'a>> {
        let token = self.lexeme()?;
        if !token
            .iter()
            .all(|&b| b.is_ascii_digit() || b"+-.".contains(&b))
            || token.len() > 64
        {
            return None;
        }
        let text = str::from_utf8(token).ok()?;
        if token.contains(&b'.') {
            let n = text.parse::<f64>().ok()?;
            return n.is_finite().then_some(Value::Number(Number::Float(n)));
        }
        let n = text.parse::<i64>().ok()?;
        // Standalone scalar members are flushed by stock one token at a time.
        if depth > 0 && n > 0 && n <= i64::from(u32::MAX) {
            let mut lookahead = *self;
            lookahead.skip();
            if lookahead
                .lexeme()
                .and_then(unsigned)
                .is_some_and(|n| n <= 65_535)
            {
                lookahead.skip();
                if lookahead.lexeme() == Some(b"R") {
                    self.data = lookahead.data;
                    return Some(Value::Ref(n as u32));
                }
            }
        }
        Some(Value::Number(Number::Int(n)))
    }

    fn string(&mut self) -> Option<Value<'a>> {
        let mut depth = 1;
        let mut bytes = Vec::new();
        while let Some((&byte, rest)) = self.data.split_first() {
            self.data = rest;
            match byte {
                b'\\' => {
                    bytes.extend(self.escape()?);
                    continue;
                }
                b'(' => depth += 1,
                b')' => {
                    depth -= 1;
                    if depth == 0 {
                        return Some(Value::Bytes(bytes));
                    }
                }
                _ => {}
            }
            bytes.push(byte);
        }
        None
    }

    fn escape(&mut self) -> Option<Option<u8>> {
        let (&byte, rest) = self.data.split_first()?;
        self.data = rest;
        match byte {
            b'b' => Some(Some(8)),
            b't' => Some(Some(b'\t')),
            b'n' => Some(Some(b'\n')),
            b'f' => Some(Some(12)),
            b'r' => Some(Some(b'\r')),
            b'(' | b')' | b'\\' => Some(Some(byte)),
            b'0'..=b'7' => {
                let mut code = u16::from(byte - b'0');
                for _ in 0..2 {
                    let Some((&digit @ b'0'..=b'7', rest)) = self.data.split_first() else {
                        break;
                    };
                    code = 8 * code + u16::from(digit - b'0');
                    self.data = rest;
                }
                Some(Some(u8::try_from(code).ok()?))
            }
            b'\n' => Some(None),
            b'\r' => {
                // Stock only consumes the LF when the next byte is in
                // this PDFStreamParser buffer. Use the stream-relative
                // position, including the ObjStm header and prior members.
                let next = self.end - self.data.len();
                if next % PDFMINER_BUFFER_BYTES != 0 && self.data.first() == Some(&b'\n') {
                    self.data = &self.data[1..];
                }
                Some(None)
            }
            _ => None,
        }
    }

    fn hex(&mut self) -> Option<Value<'a>> {
        let mut high = None;
        let mut bytes = Vec::new();
        for (at, &byte) in self.data.iter().enumerate() {
            if byte == b'>' {
                self.data = &self.data[at + 1..];
                bytes.extend(high);
                return Some(Value::Bytes(bytes));
            }
            if white(byte) {
                continue;
            }
            let digit = nibble(byte)?;
            match high.take() {
                Some(hi) => bytes.push(16 * hi + digit),
                None => high = Some(digit),
            }
        }
        None
    }

    fn value(&mut self, depth: usize) -> Option<Value<'a>> {
        self.budget = self.budget.checked_sub(1)?;
        if depth > MAX_DEPTH {
            return None;
        }
        self.skip();
        match *self.data.first()? {
            b'/' => self.name().map(Value::Name),
            b'+' | b'-' | b'.' | b'0'..=b'9' => self.number(depth),
            b'(' => {
                self.take(b"(");
                self.string()
            }
            b'[' => {
                self.take(b"[");
                let mut values = Vec::new();
                loop {
                    self.skip();
                    if self.take(b"]") {
                        return Some(Value::Array(values));
                    }
                    values.push(self.value(depth + 1)?);
                }
            }
            b'<' if self.take(b"<<") => {
                let mut values = Vec::new();
                loop {
                    self.skip();
                    if self.take(b">>") {
                        return Some(Value::Dictionary(values));
                    }
                    let key = self.name()?;
                    values.push((key, self.value(depth + 1)?));
                }
            }
            b'<' => {
                self.take(b"<");
                self.hex()
            }
            _ => match self.lexeme()? {
                b"null" if self.allow_null => Some(Value::Null),
                b"true" => Some(Value::Boolean(true)),
                b"false" => Some(Value::Boolean(false)),
                _ => None,
            },
        }
    }
}

impl Value<'_> {
    fn into_python<'py>(
        self,
        py: Python<'py>,
        literal: &Bound<'py, PyAny>,
        keyword: &Bound<'py, PyAny>,
        reference: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyAny>> {
        Ok(match self {
            Self::Number(n) => n.into_object(py),
            Self::Boolean(b) => b.into_pyobject(py).unwrap().to_owned().into_any(),
            Self::Null => keyword.call1((PyBytes::new(py, b"null"),))?,
            Self::Name(name) => literal.call1((PyString::new(py, name),))?,
            Self::Ref(id) => reference.call1((id,))?,
            Self::Bytes(data) => PyBytes::new(py, &data).into_any(),
            Self::Array(members) => {
                let result = PyList::empty(py);
                for value in members {
                    result.append(value.into_python(py, literal, keyword, reference)?)?;
                }
                result.into_any()
            }
            Self::Dictionary(pairs) => {
                let result = PyDict::new(py);
                for (key, value) in pairs {
                    result.set_item(key, value.into_python(py, literal, keyword, reference)?)?;
                }
                result.into_any()
            }
        })
    }
}

#[pymethods]
impl ObjectStream {
    fn member<'py>(
        &self,
        py: Python<'py>,
        index: usize,
        objid: u32,
        literal: &Bound<'py, PyAny>,
        keyword: &Bound<'py, PyAny>,
        reference: &Bound<'py, PyAny>,
    ) -> PyResult<Option<(Bound<'py, PyAny>,)>> {
        let bytes = self.data.bind(py).as_bytes();
        let Some(&(id, start)) = self.members.get(index) else {
            return Ok(None);
        };
        let end = self
            .members
            .get(index + 1)
            .map_or(bytes.len(), |&(_, offset)| offset);
        if id != objid || end - start > MAX_MEMBER_BYTES {
            return Ok(None);
        }
        let mut parser = Member {
            data: &bytes[start..end],
            end,
            budget: MAX_VALUE_TOKENS,
            allow_null: true,
        };
        let Some(value) = parser.value(0) else {
            return Ok(None);
        };
        parser.skip();
        if !parser.data.is_empty() {
            return Ok(None);
        }
        // No Python value construction, interning or reference callbacks
        // run until the complete selected member has been accepted.
        let value = value.into_python(py, literal, keyword, reference)?;
        Ok(Some((value,)))
    }
}

struct DirectRecord<'a> {
    value: Value<'a>,
    payload: Option<&'a [u8]>,
}

fn read_direct(data: &[u8], objid: u32, generation: u16) -> Option<DirectRecord<'_>> {
    if data.len() > MAX_DIRECT_BYTES {
        return None;
    }
    let mut parser = Member {
        data,
        end: data.len(),
        budget: MAX_VALUE_TOKENS,
        // File objects treat null differently from PDFStreamParser.
        // Let stock handle null until the two grammar variants are owned.
        allow_null: false,
    };
    parser.skip();
    if unsigned(parser.lexeme()?)? != objid {
        return None;
    }
    parser.skip();
    if unsigned(parser.lexeme()?)? != u32::from(generation) {
        return None;
    }
    parser.skip();
    if parser.lexeme()? != b"obj" {
        return None;
    }
    let value = parser.value(0)?;
    parser.skip();
    let marker = parser.lexeme()?;
    if data[..data.len() - parser.data.len()].contains(&0) {
        return None;
    }
    let payload = match marker {
        b"endobj" => None,
        b"stream" => {
            let Value::Dictionary(ref attrs) = value else {
                return None;
            };
            let mut lengths = attrs.iter().filter(|(key, _)| *key == "Length");
            let (_, Value::Number(Number::Int(length))) = lengths.next()? else {
                return None;
            };
            if lengths.next().is_some()
                || !(parser.take(b"\r\n") || parser.take(b"\n") || parser.take(b"\r"))
            {
                return None;
            }
            let length = usize::try_from(*length).ok()?;
            let payload = parser.data.get(..length)?;
            let trailer = &parser.data[length..];
            parser.data = trailer;
            parser.skip();
            if parser.lexeme()? != b"endstream" {
                return None;
            }
            parser.skip();
            if parser.lexeme()? != b"endobj"
                || trailer[..trailer.len() - parser.data.len()].contains(&0)
            {
                return None;
            }
            Some(payload)
        }
        _ => return None,
    };
    // A bounded read may end on the keyword itself. Require its lexical
    // boundary in the window before making any Python object.
    if !parser.data.first().is_some_and(|byte| delimiter(*byte)) {
        return None;
    }
    Some(DirectRecord { value, payload })
}

/// Materialize only a complete object at the selected xref position.
#[pyfunction]
pub(crate) fn decode_direct_object<'py>(
    py: Python<'py>,
    data: &[u8],
    identity: (u32, u16),
    literal: &Bound<'py, PyAny>,
    keyword: &Bound<'py, PyAny>,
    reference: &Bound<'py, PyAny>,
    stream: &Bound<'py, PyAny>,
) -> PyResult<Option<(Bound<'py, PyAny>,)>> {
    let Some(record) = read_direct(data, identity.0, identity.1) else {
        return Ok(None);
    };
    let value = record.value.into_python(py, literal, keyword, reference)?;
    let value = match record.payload {
        Some(payload) => stream.call1((value, PyBytes::new(py, payload)))?,
        None => value,
    };
    Ok(Some((value,)))
}
