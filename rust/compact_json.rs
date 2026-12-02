use std::collections::{HashMap, TryReserveError};
use std::io::Write;

use pyo3::exceptions::{PyMemoryError, PyOverflowError, PyRuntimeError, PyTypeError, PyValueError};
use pyo3::ffi;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyBytes, PyFloat, PyInt, PyList, PyString, PyTuple, PyType};

fn reserve_error(_: TryReserveError) -> PyErr {
    PyMemoryError::new_err(())
}

#[derive(Default)]
struct Output(Vec<u8>);

impl Output {
    #[inline]
    fn reserve(&mut self, additional: usize) -> PyResult<()> {
        if additional > self.0.capacity() - self.0.len() {
            self.grow(additional)?;
        }
        Ok(())
    }

    #[cold]
    fn grow(&mut self, additional: usize) -> PyResult<()> {
        self.0.try_reserve(additional).map_err(reserve_error)
    }

    #[inline]
    fn push(&mut self, value: u8) -> PyResult<()> {
        self.reserve(1)?;
        self.0.push(value);
        Ok(())
    }

    #[inline]
    fn extend(&mut self, value: &[u8]) -> PyResult<()> {
        self.reserve(value.len())?;
        self.0.extend_from_slice(value);
        Ok(())
    }

    fn into_bytes(self, py: Python<'_>) -> PyResult<Bound<'_, PyBytes>> {
        let len = isize::try_from(self.0.len()).map_err(|_| PyMemoryError::new_err(()))?;
        // CPython copies the initialized slice once. A null return carries
        // its exception and must be checked before constructing a Bound.
        unsafe {
            let bytes = ffi::PyBytes_FromStringAndSize(self.0.as_ptr().cast(), len);
            Ok(Bound::from_owned_ptr_or_err(py, bytes)?.cast_into_unchecked())
        }
    }
}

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
        input: &Bound<'py, PyList>,
        page_kind: &Bound<'py, PyType>,
    ) -> PyResult<Self> {
        let mut records = HashMap::new();
        records.try_reserve(input.len()).map_err(reserve_error)?;
        for entry in input.iter() {
            let (class, names, document) =
                entry.extract::<(Bound<'py, PyType>, Bound<'py, PyTuple>, bool)>()?;
            let mut fields = Vec::new();
            fields
                .try_reserve_exact(names.len())
                .map_err(reserve_error)?;
            for name in names.iter() {
                let name = name.cast_into_exact::<PyString>()?;
                let name_text = name.to_str()?;
                let mut key = Output::default();
                quoted(&mut key, name_text.as_bytes())?;
                key.extend(b": ")?;
                let omit_none = document && name_text == "insurance";
                fields.push(Field {
                    name,
                    key: key.0,
                    omit_none,
                });
            }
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

fn quoted(output: &mut Output, value: &[u8]) -> PyResult<()> {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    output.push(b'"')?;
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
        output.extend(&value[begin..end])?;
        if escape.is_empty() {
            output.extend(&[
                b'\\',
                b'u',
                b'0',
                b'0',
                HEX[(byte >> 4) as usize],
                HEX[(byte & 15) as usize],
            ])?;
        } else {
            output.extend(escape)?;
        }
        begin = end + 1;
    }
    output.extend(&value[begin..])?;
    output.push(b'"')
}

#[derive(Clone, Copy, Default)]
struct FloatSpelling {
    bits: u64,
    bytes: [u8; 32],
    length: usize,
}

struct Writer {
    output: Output,
    floats: Vec<FloatSpelling>,
}

fn builtin_repr<'py>(
    value: &Bound<'py, PyAny>,
    base: &Bound<'py, PyType>,
) -> PyResult<Bound<'py, PyString>> {
    let py = value.py();
    // Only called on verified int/float instances with their static built-in
    // base. The base repr slot reads the value without subclass dispatch.
    unsafe {
        let slot = ffi::PyType_GetSlot(base.as_type_ptr(), ffi::Py_tp_repr);
        if slot.is_null() {
            return Err(PyErr::take(py)
                .unwrap_or_else(|| PyRuntimeError::new_err("missing built-in numeric repr slot")));
        }
        let repr: ffi::reprfunc = std::mem::transmute(slot);
        Ok(
            Bound::from_owned_ptr_or_err(py, repr(value.as_ptr()))?
                .cast_into_exact::<PyString>()?,
        )
    }
}

impl Writer {
    fn float(&mut self, value: &Bound<'_, PyFloat>, subclass: bool) -> PyResult<()> {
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
            let repr = if subclass {
                builtin_repr(value.as_any(), &value.py().get_type::<PyFloat>())?
            } else {
                value.repr()?
            };
            let bytes = repr.to_str()?.as_bytes();
            if bytes.len() > cached.bytes.len() {
                return self.output.extend(bytes);
            }
            cached.bytes[..bytes.len()].copy_from_slice(bytes);
            cached.bits = bits;
            cached.length = bytes.len();
        }
        self.output.extend(&cached.bytes[..cached.length])
    }

    #[inline]
    fn integer(&mut self, value: &Bound<'_, PyAny>, subclass: bool) -> PyResult<()> {
        // For a verified PyLong (including subclasses), PyLong_AsLongLong
        // reads the underlying value without calling the numeric protocol.
        match value.extract::<i64>() {
            Ok(integer) => {
                // The sign and decimal digits of any i64 fit in 20 bytes.
                self.output.reserve(20)?;
                write!(self.output.0, "{integer}")?;
                Ok(())
            }
            Err(error) if error.is_instance_of::<PyOverflowError>(value.py()) => {
                let repr = if subclass {
                    builtin_repr(value, &value.py().get_type::<PyInt>())?
                } else {
                    value.repr()?
                };
                self.output.extend(repr.to_str()?.as_bytes())
            }
            Err(error) => Err(error),
        }
    }

    #[cold]
    fn primitive_subclass(&mut self, value: &Bound<'_, PyAny>) -> PyResult<()> {
        // These casts use the concrete built-in type checks, not Python
        // isinstance or a lookup on the user class.
        if let Ok(text) = value.cast::<PyString>() {
            quoted(&mut self.output, text.to_str()?.as_bytes())
        } else if let Ok(number) = value.cast::<PyFloat>() {
            self.float(number, true)
        } else if value.cast::<PyInt>().is_ok() {
            self.integer(value, true)
        } else {
            Err(PyTypeError::new_err("unsupported Rust compact JSON value"))
        }
    }

    fn value(
        &mut self,
        value: &Bound<'_, PyAny>,
        schema: &Schema<'_>,
        depth: usize,
    ) -> PyResult<()> {
        if depth > 128 {
            return Err(PyValueError::new_err("Rust compact JSON nesting limit"));
        }
        let kind = value.get_type().as_ptr() as usize;
        if schema.strings.contains(&kind) {
            quoted(
                &mut self.output,
                value.cast::<PyString>()?.to_str()?.as_bytes(),
            )?;
        } else if kind == schema.float {
            self.float(value.cast_exact::<PyFloat>()?, false)?;
        } else if kind == schema.int {
            self.integer(value, false)?;
        } else if value.is_none() {
            self.output.extend(b"null")?;
        } else if kind == schema.boolean {
            self.output
                .extend(if value.cast_exact::<PyBool>()?.is_true() {
                    b"true"
                } else {
                    b"false"
                })?;
        } else if kind == schema.tuple || kind == schema.list {
            self.output.push(b'[')?;
            if kind == schema.tuple {
                for (index, item) in value.cast_exact::<PyTuple>()?.iter_borrowed().enumerate() {
                    if index > 0 {
                        self.output.extend(b", ")?;
                    }
                    self.value(&item, schema, depth + 1)?;
                }
            } else {
                for (index, item) in value.cast_exact::<PyList>()?.iter().enumerate() {
                    if index > 0 {
                        self.output.extend(b", ")?;
                    }
                    self.value(&item, schema, depth + 1)?;
                }
            }
            self.output.push(b']')?;
        } else if let Some(fields) = schema.records.get(&kind) {
            self.output.push(b'{')?;
            let mut first = true;
            for field in fields {
                let member = value.getattr(&field.name)?;
                if field.omit_none && member.is_none() {
                    continue;
                }
                if !first {
                    self.output.extend(b", ")?;
                }
                first = false;
                self.output.extend(&field.key)?;
                self.value(&member, schema, depth + 1)?;
            }
            self.output.push(b'}')?;
        } else {
            return self.primitive_subclass(value);
        }
        Ok(())
    }
}

#[pyfunction]
pub(crate) fn _write_compact_json<'py>(
    document: &Bound<'py, PyAny>,
    records: &Bound<'py, PyList>,
    page_kind: &Bound<'py, PyType>,
) -> PyResult<Bound<'py, PyBytes>> {
    let py = document.py();
    let schema = Schema::new(py, records, page_kind)?;
    let mut floats = Vec::new();
    floats.try_reserve_exact(8192).map_err(reserve_error)?;
    floats.resize(8192, FloatSpelling::default());
    let mut writer = Writer {
        output: Output::default(),
        floats,
    };
    writer.value(document, &schema, 0)?;
    writer.output.push(b'\n')?;
    writer.output.into_bytes(py)
}
