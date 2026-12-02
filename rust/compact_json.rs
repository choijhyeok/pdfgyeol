use std::collections::HashMap;
use std::io::Write;
use std::time::Instant;

use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyBytes, PyFloat, PyInt, PyList, PyString, PyTuple, PyType};

type SchemaInput<'py> = Vec<(Bound<'py, PyType>, Vec<Bound<'py, PyString>>, bool)>;
type PhaseTimes = (u64, u64, u64);

struct Field<'py> {
    name: Bound<'py, PyString>,
    key: Vec<u8>,
    omit_none: bool,
}

struct Schema<'py> {
    records: HashMap<usize, Vec<Field<'py>>>,
    strings: [usize; 2],
    tuple: usize,
    list: usize,
    int: usize,
    float: usize,
    boolean: usize,
}

impl<'py> Schema<'py> {
    fn new(
        py: Python<'py>,
        input: SchemaInput<'py>,
        page_kind: &Bound<'py, PyType>,
    ) -> PyResult<Self> {
        let mut records = HashMap::with_capacity(input.len());
        for (class, names, document) in input {
            let fields = names
                .into_iter()
                .map(|name| {
                    let name_text = name.to_str()?;
                    let mut key = Vec::new();
                    quoted(&mut key, name_text.as_bytes());
                    key.extend_from_slice(b": ");
                    let omit_none = document && name_text == "insurance";
                    Ok(Field {
                        name,
                        key,
                        omit_none,
                    })
                })
                .collect::<PyResult<Vec<_>>>()?;
            records.insert(class.as_ptr() as usize, fields);
        }
        Ok(Self {
            records,
            strings: [
                py.get_type::<PyString>().as_ptr() as usize,
                page_kind.as_ptr() as usize,
            ],
            tuple: py.get_type::<PyTuple>().as_ptr() as usize,
            list: py.get_type::<PyList>().as_ptr() as usize,
            int: py.get_type::<PyInt>().as_ptr() as usize,
            float: py.get_type::<PyFloat>().as_ptr() as usize,
            boolean: py.get_type::<PyBool>().as_ptr() as usize,
        })
    }
}

fn quoted(output: &mut Vec<u8>, value: &[u8]) {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    output.push(b'"');
    let mut begin = 0;
    for (end, &byte) in value.iter().enumerate() {
        let escape: &[u8] = match byte {
            b'"' => b"\\\"",
            b'\\' => b"\\\\",
            b'\x08' => b"\\b",
            b'\x0c' => b"\\f",
            b'\n' => b"\\n",
            b'\r' => b"\\r",
            b'\t' => b"\\t",
            0..=31 => b"",
            _ => continue,
        };
        output.extend_from_slice(&value[begin..end]);
        if escape.is_empty() {
            output.extend_from_slice(b"\\u00");
            output.push(HEX[(byte >> 4) as usize]);
            output.push(HEX[(byte & 15) as usize]);
        } else {
            output.extend_from_slice(escape);
        }
        begin = end + 1;
    }
    output.extend_from_slice(&value[begin..]);
    output.push(b'"');
}

#[derive(Clone, Copy, Default)]
struct FloatSpelling {
    bits: u64,
    bytes: [u8; 32],
    length: usize,
}

struct Writer {
    output: Vec<u8>,
    floats: Vec<FloatSpelling>,
}

impl Writer {
    fn float(&mut self, value: &Bound<'_, PyFloat>) -> PyResult<()> {
        let number = value.value();
        let bits = number.to_bits();
        if !number.is_finite() {
            return Err(PyValueError::new_err(
                "Out of range float values are not JSON compliant",
            ));
        }
        let index = (bits ^ bits.rotate_left(29)).wrapping_mul(0x9e3779b97f4a7c15) >> 51;
        let cached = &mut self.floats[index as usize];
        if cached.bits != bits || cached.length == 0 {
            // Use CPython's spelling for exact floats, including signed zero
            // and the exponent cutoffs. Cache spellings only within this call.
            let repr = value.repr()?;
            let bytes = repr.to_str()?.as_bytes();
            if bytes.len() > cached.bytes.len() {
                self.output.extend_from_slice(bytes);
                return Ok(());
            }
            cached.bytes[..bytes.len()].copy_from_slice(bytes);
            cached.bits = bits;
            cached.length = bytes.len();
        }
        self.output
            .extend_from_slice(&cached.bytes[..cached.length]);
        Ok(())
    }

    fn value(
        &mut self,
        value: &Bound<'_, PyAny>,
        schema: &Schema<'_>,
        depth: usize,
    ) -> PyResult<()> {
        if depth > 128 {
            return Err(PyValueError::new_err(
                "experimental compact JSON nesting limit",
            ));
        }
        let kind = value.get_type().as_ptr() as usize;
        if schema.strings.contains(&kind) {
            quoted(
                &mut self.output,
                value.cast::<PyString>()?.to_str()?.as_bytes(),
            );
        } else if kind == schema.float {
            self.float(value.cast_exact::<PyFloat>()?)?;
        } else if kind == schema.int {
            if let Ok(integer) = value.extract::<i64>() {
                write!(self.output, "{integer}").expect("writing to Vec cannot fail");
            } else {
                self.output
                    .extend_from_slice(value.repr()?.to_str()?.as_bytes());
            }
        } else if value.is_none() {
            self.output.extend_from_slice(b"null");
        } else if kind == schema.boolean {
            self.output
                .extend_from_slice(if value.cast_exact::<PyBool>()?.is_true() {
                    b"true"
                } else {
                    b"false"
                });
        } else if kind == schema.tuple || kind == schema.list {
            self.output.push(b'[');
            if kind == schema.tuple {
                for (index, item) in value.cast_exact::<PyTuple>()?.iter_borrowed().enumerate() {
                    if index > 0 {
                        self.output.extend_from_slice(b", ");
                    }
                    self.value(&item, schema, depth + 1)?;
                }
            } else {
                for (index, item) in value.cast_exact::<PyList>()?.iter().enumerate() {
                    if index > 0 {
                        self.output.extend_from_slice(b", ");
                    }
                    self.value(&item, schema, depth + 1)?;
                }
            }
            self.output.push(b']');
        } else if let Some(fields) = schema.records.get(&kind) {
            self.output.push(b'{');
            let mut first = true;
            for field in fields {
                let member = value.getattr(&field.name)?;
                if field.omit_none && member.is_none() {
                    continue;
                }
                if !first {
                    self.output.extend_from_slice(b", ");
                }
                first = false;
                self.output.extend_from_slice(&field.key);
                self.value(&member, schema, depth + 1)?;
            }
            self.output.push(b'}');
        } else {
            return Err(PyTypeError::new_err(
                "unsupported experimental compact JSON value",
            ));
        }
        Ok(())
    }
}

#[pyfunction]
pub(crate) fn _write_compact_json<'py>(
    document: &Bound<'py, PyAny>,
    records: SchemaInput<'py>,
    page_kind: &Bound<'py, PyType>,
) -> PyResult<(Bound<'py, PyBytes>, PhaseTimes)> {
    let start = Instant::now();
    let py = document.py();
    let schema = Schema::new(py, records, page_kind)?;
    let mut writer = Writer {
        output: Vec::new(),
        floats: vec![FloatSpelling::default(); 8192],
    };
    let ready = Instant::now();
    writer.value(document, &schema, 0)?;
    writer.output.push(b'\n');
    let encoded = Instant::now();
    let result = PyBytes::new(py, &writer.output);
    let published = Instant::now();
    Ok((
        result,
        (
            ready.duration_since(start).as_nanos() as u64,
            encoded.duration_since(ready).as_nanos() as u64,
            published.duration_since(encoded).as_nanos() as u64,
        ),
    ))
}
