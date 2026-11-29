//! Bounded grammar for an ordinary indirect object at a stock xref offset.
use pyo3::prelude::*;
use pyo3::types::{PyByteArray, PyBytes, PyDict, PyList, PyString, PyType};

use crate::{delimiter, nibble, white, Number, PDFMINER_BUFFER_BYTES};

const WINDOW: usize = 2 * PDFMINER_BUFFER_BYTES;
const MAX_DEPTH: usize = 24;
const MAX_VALUES: usize = 2048;

enum Value<'a> {
    Number(Number),
    Boolean(bool),
    Null,
    Name(&'a str),
    String(&'a [u8]),
    Hex(Vec<u8>),
    Reference(i64),
    Array(Vec<Value<'a>>),
    Dict(Vec<(&'a str, Value<'a>)>),
}

impl Value<'_> {
    fn stock_names(
        &self,
        table: &Bound<'_, PyDict>,
        literal: &Bound<'_, PyType>,
    ) -> PyResult<bool> {
        fn stock_name(
            name: &str,
            table: &Bound<'_, PyDict>,
            literal: &Bound<'_, PyType>,
        ) -> PyResult<bool> {
            let Some(current) = table.get_item(name)? else {
                return Ok(true);
            };
            if !current.get_type().is(literal) {
                return Ok(false);
            }
            let Ok(name_attr) = current.getattr(pyo3::intern!(table.py(), "name")) else {
                return Ok(false);
            };
            Ok(name_attr
                .cast_exact::<PyString>()
                .is_ok_and(|current| current.to_str().is_ok_and(|text| text == name)))
        }
        match self {
            Self::Name(name) => stock_name(name, table, literal),
            Self::Array(items) => {
                for item in items {
                    if !item.stock_names(table, literal)? {
                        return Ok(false);
                    }
                }
                Ok(true)
            }
            Self::Dict(items) => {
                for (key, value) in items {
                    if !stock_name(key, table, literal)? || !value.stock_names(table, literal)? {
                        return Ok(false);
                    }
                }
                Ok(true)
            }
            _ => Ok(true),
        }
    }
}

struct Scan<'a> {
    data: &'a [u8],
    pos: usize,
    values: usize,
    string: bool,
}

impl<'a> Scan<'a> {
    fn peek(&self) -> Option<u8> {
        self.data.get(self.pos).copied()
    }

    fn take(&mut self, n: usize) -> Option<&'a [u8]> {
        let result = self.data.get(self.pos..self.pos.checked_add(n)?)?;
        self.pos += n;
        Some(result)
    }

    fn skip(&mut self) {
        loop {
            match self.peek() {
                Some(b'%') => {
                    while self.peek().is_some_and(|c| !matches!(c, b'\r' | b'\n')) {
                        self.pos += 1;
                    }
                }
                Some(b) if white(b) => self.pos += 1,
                _ => break,
            }
        }
    }

    fn starts(&self, bytes: &[u8]) -> bool {
        self.data[self.pos..].starts_with(bytes)
    }

    fn word(&mut self, bytes: &[u8]) -> Option<()> {
        if self.starts(bytes)
            && self
                .data
                .get(self.pos + bytes.len())
                .copied()
                .is_some_and(delimiter)
        {
            self.pos += bytes.len();
            Some(())
        } else {
            None
        }
    }

    fn number(&mut self) -> Option<Number> {
        let start = self.pos;
        if matches!(self.peek(), Some(b'+' | b'-')) {
            self.pos += 1;
        }
        while self.peek().is_some_and(|b| b.is_ascii_digit()) {
            self.pos += 1;
        }
        let real = self.peek() == Some(b'.');
        if real {
            self.pos += 1;
            while self.peek().is_some_and(|b| b.is_ascii_digit()) {
                self.pos += 1;
            }
        }
        if start == self.pos || self.pos - start > 64 || !self.peek().is_some_and(delimiter) {
            return None;
        }
        let text = std::str::from_utf8(&self.data[start..self.pos]).ok()?;
        if real {
            Some(Number::Float(text.parse().ok()?))
        } else {
            Some(Number::Int(text.parse().ok()?))
        }
    }

    fn name(&mut self) -> Option<&'a str> {
        if self.take(1)? != b"/" {
            return None;
        }
        let start = self.pos;
        while self.peek().is_some_and(|b| !delimiter(b) && b != 0) {
            self.pos += 1;
        }
        if self.pos == start || self.peek() == Some(b'#') {
            return None;
        }
        std::str::from_utf8(&self.data[start..self.pos]).ok()
    }

    fn string(&mut self) -> Option<Value<'a>> {
        self.pos += 1;
        let start = self.pos;
        let mut depth = 1;
        loop {
            let byte = self.take(1)?[0];
            match byte {
                b'(' => depth += 1,
                b')' => {
                    depth -= 1;
                    if depth == 0 {
                        self.string = true;
                        return Some(Value::String(&self.data[start..self.pos - 1]));
                    }
                }
                b'\\' => return None, // Escape state stays in the stock lexer.
                _ => (),
            }
        }
    }

    fn hex(&mut self) -> Option<Value<'a>> {
        self.pos += 1;
        let mut bytes = Vec::new();
        let mut high = None;
        loop {
            let byte = self.take(1)?[0];
            if byte == b'>' {
                // Match pdfminer's treatment of a final single nibble.
                bytes.extend(high);
                return Some(Value::Hex(bytes));
            }
            if !white(byte) {
                let digit = nibble(byte)?;
                if let Some(prefix) = high.take() {
                    bytes.push(16 * prefix + digit);
                } else {
                    high = Some(digit);
                }
            }
        }
    }

    fn value(&mut self, depth: usize) -> Option<Value<'a>> {
        self.values += 1;
        if depth > MAX_DEPTH || self.values > MAX_VALUES {
            return None;
        }
        self.skip();
        match self.peek()? {
            b'[' => {
                self.pos += 1;
                let mut items = Vec::new();
                loop {
                    self.skip();
                    if self.peek() == Some(b']') {
                        self.pos += 1;
                        return Some(Value::Array(items));
                    }
                    items.push(self.value(depth + 1)?);
                }
            }
            b'<' if self.starts(b"<<") => {
                self.pos += 2;
                let mut items = Vec::new();
                loop {
                    self.skip();
                    if self.starts(b">>") {
                        self.pos += 2;
                        return Some(Value::Dict(items));
                    }
                    items.push((self.name()?, self.value(depth + 1)?));
                }
            }
            b'<' => self.hex(),
            b'(' => self.string(),
            b'/' => self.name().map(Value::Name),
            b't' => self.word(b"true").map(|()| Value::Boolean(true)),
            b'f' => self.word(b"false").map(|()| Value::Boolean(false)),
            b'n' => self.word(b"null").map(|()| Value::Null),
            b'+' | b'-' | b'.' | b'0'..=b'9' => {
                let number = self.number()?;
                let end = self.pos;
                if let Number::Int(id) = number {
                    self.skip();
                    if let Some(Number::Int(generation)) = self.number() {
                        self.skip();
                        if self.word(b"R").is_some() {
                            return (id > 0 && (0..=65535).contains(&generation))
                                .then_some(Value::Reference(id));
                        }
                    }
                    self.pos = end;
                }
                Some(Value::Number(number))
            }
            _ => None,
        }
    }

    fn eol(&mut self) -> Option<()> {
        let byte = self.take(1)?[0];
        if byte == b'\r' && self.peek() == Some(b'\n') {
            self.pos += 1;
        }
        matches!(byte, b'\r' | b'\n').then_some(())
    }
}

struct Factories<'py> {
    doc: Bound<'py, PyAny>,
    literal: Bound<'py, PyAny>,
    name: Bound<'py, PyAny>,
    reference: Bound<'py, PyAny>,
    stream: Bound<'py, PyAny>,
}

impl<'py> Factories<'py> {
    fn value(&self, py: Python<'py>, value: Value<'_>) -> PyResult<Bound<'py, PyAny>> {
        Ok(match value {
            Value::Number(n) => n.into_object(py),
            Value::Boolean(b) => b.into_pyobject(py).unwrap().to_owned().into_any(),
            Value::Null => py.None().into_bound(py),
            Value::Name(n) => self.literal.call1((n,))?,
            Value::String(bytes) => PyBytes::new(py, bytes).into_any(),
            Value::Hex(bytes) => PyBytes::new(py, &bytes).into_any(),
            Value::Reference(id) => self.reference.call1((&self.doc, id))?,
            Value::Array(items) => {
                let list = PyList::empty(py);
                for item in items {
                    list.append(self.value(py, item)?)?;
                }
                list.into_any()
            }
            Value::Dict(items) => {
                // Intern all keys in lexical order, even where pdfminer
                // drops a null value. Convert keys when the dictionary closes.
                let mut pairs = Vec::with_capacity(items.len());
                for (key, value) in items {
                    pairs.push((self.literal.call1((key,))?, self.value(py, value)?));
                }
                let dict = PyDict::new(py);
                for (key, value) in pairs {
                    if !value.is_none() {
                        dict.set_item(self.name.call1((key,))?, value)?;
                    }
                }
                dict.into_any()
            }
        })
    }
}

struct Indirect<'a> {
    value: Value<'a>,
    stream: Option<(&'a [u8], usize)>,
    endobj: usize,
    buffer: usize,
    cursor: usize,
    string: bool,
}

fn scan(data: &[u8], id: i64) -> Option<Indirect<'_>> {
    let mut s = Scan {
        data,
        pos: 0,
        values: 0,
        string: false,
    };
    if !matches!(s.number()?, Number::Int(n) if n == id && n > 0) {
        return None;
    }
    s.skip();
    if !matches!(s.number()?, Number::Int(n) if (0..=65535).contains(&n)) {
        return None;
    }
    s.skip();
    s.word(b"obj")?;
    let value = s.value(0)?;
    s.skip();
    let mut stream = None;
    if s.word(b"stream").is_some() {
        let Value::Dict(attrs) = &value else {
            return None;
        };
        let mut sizes = attrs.iter().filter(|(key, _)| *key == "Length");
        let (_, Value::Number(Number::Int(len))) = sizes.next()? else {
            return None;
        };
        if sizes.next().is_some()
            || attrs.iter().any(|(key, value)| {
                *key == "Type" && matches!(value, Value::Name("XRef" | "ObjStm"))
            })
        {
            return None;
        }
        while matches!(s.peek(), Some(b' ' | b'\t')) {
            s.pos += 1;
        }
        s.eol()?;
        let bytes = s.take(usize::try_from(*len).ok()?)?;
        if !s.starts(b"endstream") {
            s.eol()?;
        } else if !bytes.is_empty() && !matches!(bytes.last(), Some(b'\r' | b'\n')) {
            return None;
        }
        let pos = s.pos;
        s.word(b"endstream")?;
        stream = Some((bytes, pos));
        s.skip();
    }
    let endobj = s.pos;
    s.word(b"endobj")?;
    let start = stream.map_or(0, |(_, pos)| pos);
    let buffer = start + (s.pos - start) / PDFMINER_BUFFER_BYTES * PDFMINER_BUFFER_BYTES;
    // Stock leaves the entire last read block in the parser's buffer.
    if data.len() == WINDOW && buffer + PDFMINER_BUFFER_BYTES > WINDOW {
        return None;
    }
    Some(Indirect {
        value,
        stream,
        endobj,
        buffer,
        cursor: s.pos,
        string: s.string,
    })
}

type ObjectResult<'py> = (
    Bound<'py, PyAny>,
    Bound<'py, PyBytes>,
    usize,
    usize,
    usize,
    Option<usize>,
    bool,
);
type FactoryArgs<'py> = (
    Bound<'py, PyAny>,
    Bound<'py, PyAny>,
    Bound<'py, PyAny>,
    Bound<'py, PyAny>,
    Bound<'py, PyAny>,
    Bound<'py, PyDict>,
    Bound<'py, PyType>,
    Bound<'py, PyAny>,
);

/// A decline is decided before invoking Python factories or touching parser state.
#[pyfunction]
pub(crate) fn parse_indirect<'py>(
    py: Python<'py>,
    data: &[u8],
    objid: i64,
    factories: FactoryArgs<'py>,
    approved: &Bound<'py, PyAny>,
) -> PyResult<Option<ObjectResult<'py>>> {
    if data.len() > WINDOW {
        return Ok(None);
    }
    let Some(object) = scan(data, objid) else {
        return Ok(None);
    };
    if !approved.call0()?.is_truthy()? {
        return Ok(None);
    }
    let (doc, literal, name, reference, stream, symbols, literal_type, bytearray) = factories;
    if !bytearray.is(py.get_type::<PyByteArray>()) {
        return Ok(None);
    }
    if !object.value.stock_names(&symbols, &literal_type)? {
        return Ok(None);
    }
    let factories = Factories {
        doc,
        literal,
        name,
        reference,
        stream,
    };
    let mut value = factories.value(py, object.value)?;
    if let Some((data, _)) = object.stream {
        value = factories
            .stream
            .call1((value, PyBytes::new(py, data), py.None()))?;
    }
    let last = &data[object.buffer..data.len().min(object.buffer + PDFMINER_BUFFER_BYTES)];
    Ok(Some((
        value,
        PyBytes::new(py, last),
        object.buffer,
        object.cursor,
        object.endobj,
        object.stream.map(|(_, pos)| pos),
        object.string,
    )))
}
