use pyo3::types::{PyBytes, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple};
use pyo3::{ffi, prelude::*, Borrowed};

const MAX_RUN_ITEMS: usize = 4096;
const COMPACT_MIN_ITEMS: usize = 8;
const GLYPH_FIELDS: usize = 7;

#[derive(Clone, Copy)]
struct Number {
    value: f64,
    integer: bool,
}

impl Number {
    fn from_python(value: &Bound<'_, PyAny>) -> Option<Self> {
        if let Ok(value) = value.cast_exact::<PyFloat>() {
            let value = value.value();
            return value.is_finite().then_some(Self {
                value,
                integer: false,
            });
        }
        // Integral coordinates remain exact when converted to doubles. An
        // integral starting position is further restricted to zero below.
        let value: i32 = value.cast_exact::<PyInt>().ok()?.extract().ok()?;
        Some(Self {
            value: f64::from(value),
            integer: true,
        })
    }

    fn times_zero(self, integer: bool) -> f64 {
        if integer && self.integer {
            0.0
        } else {
            self.value * 0.0
        }
    }
}

fn numbers<const N: usize>(values: &Bound<'_, PyTuple>) -> Option<[Number; N]> {
    if values.len() != N {
        return None;
    }
    let mut result = [Number {
        value: 0.0,
        integer: false,
    }; N];
    for (value, output) in values.iter().zip(&mut result) {
        *output = Number::from_python(&value)?;
    }
    Some(result)
}

// Python min/max retain the first operand on ties, including signed zero.
fn bounds(values: [f64; 4]) -> (f64, f64) {
    let mut low = values[0];
    let mut high = low;
    for value in &values[1..] {
        if *value < low {
            low = *value;
        }
        if *value > high {
            high = *value;
        }
    }
    (low, high)
}

enum Item<'py> {
    Glyph(f64, Bound<'py, PyString>, bool),
    Offset(Number),
}

impl<'py> Item<'py> {
    fn glyph(glyph: &Bound<'py, PyTuple>) -> PyResult<Self> {
        let (width, text, space) = glyph.extract()?;
        Ok(Self::Glyph(width, text, space))
    }

    fn offset(value: &Bound<'py, PyAny>) -> Option<Self> {
        Number::from_python(value).map(Self::Offset)
    }
}

type TextPlan<'py> = Option<(f64, bool, Bound<'py, PyAny>)>;

enum Glyphs<'py> {
    Rows(Bound<'py, PyList>),
    Fields(Vec<Bound<'py, PyAny>>),
}

impl<'py> Glyphs<'py> {
    fn new(py: Python<'py>, compact: bool, upper: Option<usize>) -> Self {
        // The flat list and its iterator have a fixed setup cost per show.
        if let Some(size) = upper.filter(|size| compact && *size >= COMPACT_MIN_ITEMS) {
            Self::Fields(Vec::with_capacity(size * GLYPH_FIELDS))
        } else {
            Self::Rows(PyList::empty(py))
        }
    }

    fn finish(self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        match self {
            Self::Rows(rows) => Ok(rows.into_any()),
            Self::Fields(fields) => {
                let iter = PyList::new(py, fields)?.try_iter()?;
                // Use the CPython built-in type directly. The list iterator
                // yields consecutive groups of seven, and zip can reuse its
                // result tuple when the consumer immediately unpacks it.
                // SAFETY: PyZip_Type is an interpreter-owned static type.
                let zip = unsafe {
                    Borrowed::from_ptr(py, std::ptr::addr_of_mut!(ffi::PyZip_Type).cast())
                };
                zip.call1((&iter, &iter, &iter, &iter, &iter, &iter, &iter))
            }
        }
    }
}

/// Lay out one horizontal text-show operation without mutating its device.
/// Items are either (glyph width, Unicode text, word-space flag) or TJ offsets.
#[pyfunction]
#[pyo3(signature = (items, matrix, pos, fontsize, scaling, charspace, wordspace, rise, dxscale, descent, *, compact = false))]
#[allow(clippy::too_many_arguments)]
pub fn horizontal_glyphs<'py>(
    py: Python<'py>,
    items: &Bound<'py, PyList>,
    matrix: &Bound<'py, PyTuple>,
    pos: &Bound<'py, PyTuple>,
    fontsize: f64,
    scaling: f64,
    charspace: f64,
    wordspace: f64,
    rise: f64,
    dxscale: f64,
    descent: f64,
    compact: bool,
) -> PyResult<TextPlan<'py>> {
    if items.is_empty() || items.len() > MAX_RUN_ITEMS {
        return Ok(None);
    }
    let items = items.iter().map(|item| match item.cast_exact::<PyTuple>() {
        Ok(glyph) => Item::glyph(glyph).map(Some),
        Err(_) => Ok(Item::offset(&item)),
    });
    layout(
        py, items, matrix, pos, fontsize, scaling, charspace, wordspace, rise, dxscale, descent,
        compact,
    )
}

/// Decode exact two-byte IdentityCMap tokens with existing page-local metrics.
/// A miss or unsupported item declines the whole show without updating the cache.
#[pyfunction]
#[pyo3(signature = (seq, cache, matrix, pos, fontsize, scaling, charspace, wordspace, rise, dxscale, descent, *, compact = false))]
#[allow(clippy::too_many_arguments)]
pub fn identity_cached_glyphs<'py>(
    py: Python<'py>,
    seq: &Bound<'py, PyAny>,
    cache: &Bound<'py, PyDict>,
    matrix: &Bound<'py, PyTuple>,
    pos: &Bound<'py, PyTuple>,
    fontsize: f64,
    scaling: f64,
    charspace: f64,
    wordspace: f64,
    rise: f64,
    dxscale: f64,
    descent: f64,
    compact: bool,
) -> PyResult<TextPlan<'py>> {
    let Ok(seq) = seq.cast_exact::<PyList>() else {
        return Ok(None);
    };
    if seq.is_empty() || seq.len() > MAX_RUN_ITEMS || cache.len() > MAX_RUN_ITEMS {
        return Ok(None);
    }
    let mut size = 0;
    let mut items = seq.iter().map(|item| {
        if let Ok(bytes) = item.cast_exact::<PyBytes>() {
            let &[hi, lo] = bytes.as_bytes() else {
                return Ok(None);
            };
            size += 2;
            if size > MAX_RUN_ITEMS {
                return Ok(None);
            }
            let cid = u16::from_be_bytes([hi, lo]);
            let Some(glyph) = cache.get_item(cid)? else {
                return Ok(None);
            };
            Ok(glyph
                .cast_exact::<PyTuple>()
                .ok()
                .and_then(|glyph| Item::glyph(glyph).ok()))
        } else {
            size += 1;
            if size > MAX_RUN_ITEMS {
                return Ok(None);
            }
            Ok(Item::offset(&item))
        }
    });
    // A cold CID in the first token can defer without allocating a geometry plan.
    let Some(first) = items.next().transpose()?.flatten() else {
        return Ok(None);
    };
    let items = std::iter::once(Ok(Some(first))).chain(items);
    layout(
        py, items, matrix, pos, fontsize, scaling, charspace, wordspace, rise, dxscale, descent,
        compact,
    )
}

#[allow(clippy::too_many_arguments)]
fn layout<'py>(
    py: Python<'py>,
    items: impl Iterator<Item = PyResult<Option<Item<'py>>>>,
    matrix: &Bound<'py, PyTuple>,
    pos: &Bound<'py, PyTuple>,
    fontsize: f64,
    scaling: f64,
    charspace: f64,
    wordspace: f64,
    rise: f64,
    dxscale: f64,
    descent: f64,
    compact: bool,
) -> PyResult<TextPlan<'py>> {
    if ![
        fontsize, scaling, charspace, wordspace, rise, dxscale, descent,
    ]
    .iter()
    .all(|n| n.is_finite())
    {
        return Ok(None);
    }
    let Some([a, b, c, d, e, f]) = numbers(matrix) else {
        return Ok(None);
    };
    let Some([start_x, y]) = numbers(pos) else {
        return Ok(None);
    };
    if (start_x.integer && start_x.value != 0.0) || (y.integer && y.value != 0.0) {
        return Ok(None);
    }
    let y_c = if y.integer {
        c.times_zero(true)
    } else {
        y.value * c.value
    };
    let y_d = if y.integer {
        d.times_zero(true)
    } else {
        y.value * d.value
    };
    let lower = descent * fontsize + rise;
    let upper = lower + fontsize;
    let upright = a.value * d.value * scaling > 0.0 && b.value * c.value <= 0.0;
    let mut x = start_x.value;
    let mut integer_x = start_x.integer;
    let mut needs_spacing = false;
    let mut glyphs = Glyphs::new(py, compact, items.size_hint().1);
    for item in items {
        let Some(item) = item? else {
            return Ok(None);
        };
        if let Item::Glyph(width, text, space) = item {
            if needs_spacing {
                x += charspace;
                integer_x = false;
            }
            let x_a = if integer_x {
                a.times_zero(true)
            } else {
                x * a.value
            };
            let x_b = if integer_x {
                b.times_zero(true)
            } else {
                x * b.value
            };
            let tx = x_a + y_c + e.value;
            let ty = x_b + y_d + f.value;
            let advance = width * fontsize * scaling;

            // Match pdfminer's corner order and multiply/add order.
            let left = a.times_zero(true);
            let right = a.value * advance;
            let bottom = b.times_zero(true);
            let top = b.value * advance;
            let xs = [
                left + c.value * lower + tx,
                left + c.value * upper + tx,
                right + c.value * lower + tx,
                right + c.value * upper + tx,
            ];
            let ys = [
                bottom + d.value * lower + ty,
                top + d.value * lower + ty,
                top + d.value * upper + ty,
                bottom + d.value * upper + ty,
            ];
            if !xs.iter().chain(&ys).all(|n| n.is_finite()) || !advance.is_finite() {
                return Ok(None);
            }
            let (x0, x1) = bounds(xs);
            let (y0, y1) = bounds(ys);
            let width = x1 - x0;
            let height = y1 - y0;
            if !width.is_finite() || !height.is_finite() {
                return Ok(None);
            }
            match &mut glyphs {
                Glyphs::Rows(rows) => {
                    rows.append((text, tx, ty, advance, (x0, y0, x1, y1), width, height))?;
                }
                Glyphs::Fields(fields) => {
                    fields.extend([
                        text.into_any(),
                        PyFloat::new(py, tx).into_any(),
                        PyFloat::new(py, ty).into_any(),
                        PyFloat::new(py, advance).into_any(),
                        PyTuple::new(py, [x0, y0, x1, y1])?.into_any(),
                        PyFloat::new(py, width).into_any(),
                        PyFloat::new(py, height).into_any(),
                    ]);
                }
            }
            x += advance;
            if space && wordspace != 0.0 {
                x += wordspace;
            }
        } else if let Item::Offset(offset) = item {
            x -= offset.value * dxscale;
        }
        integer_x = false;
        needs_spacing = true;
        if !x.is_finite() {
            return Ok(None);
        }
    }
    Ok(Some((x, upright, glyphs.finish(py)?)))
}
