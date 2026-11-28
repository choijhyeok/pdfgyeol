use pyo3::types::{PyBool, PyBytes, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple};
use std::collections::HashMap;

use pyo3::{intern, prelude::*};

const MAX_RUN_ITEMS: usize = 4096;
const MAX_CID_ENTRIES: usize = 1 << 16;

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
    for (value, output) in values.iter_borrowed().zip(&mut result) {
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
        if glyph.len() == 3 {
            let width = glyph.get_borrowed_item(0)?;
            let text = glyph.get_borrowed_item(1)?;
            let space = glyph.get_borrowed_item(2)?;
            if let (Ok(width), Ok(text), Ok(space)) = (
                width.cast_exact::<PyFloat>(),
                text.cast_exact::<PyString>(),
                space.cast_exact::<PyBool>(),
            ) {
                return Ok(Self::Glyph(width.value(), text.to_owned(), space.is_true()));
            }
        }
        let (width, text, space) = glyph.extract()?;
        Ok(Self::Glyph(width, text, space))
    }

    fn offset(value: &Bound<'py, PyAny>) -> Option<Self> {
        Number::from_python(value).map(Self::Offset)
    }
}

type TextPlan<'py> = Option<(f64, bool, Bound<'py, PyList>)>;
type CachedTextPlan<'py> = Option<((f64, bool, Bound<'py, PyList>), usize)>;

/// Read pdfminer's resolved ToUnicode and W tables for one show. The owner
/// keeps decoding and resource initialization. Holding live dictionaries
/// here avoids retaining an earlier revision of either table across shows.
struct CidMetrics<'py> {
    unicode: Bound<'py, PyDict>,
    widths: Bound<'py, PyDict>,
    default_width: f64,
    scale: f64,
}

fn metric(value: &Bound<'_, PyAny>) -> Option<f64> {
    if let Ok(value) = value.cast_exact::<PyFloat>() {
        return Some(value.value());
    }
    value.cast_exact::<PyInt>().ok()?.extract().ok()
}

impl<'py> CidMetrics<'py> {
    fn lookup(&self, cid: u16) -> PyResult<Option<Item<'py>>> {
        let key = cid.into_pyobject(self.unicode.py())?;
        let Some(text) = self.unicode.get_item(&key)? else {
            return Ok(None);
        };
        let Ok(text) = text.cast_into_exact::<PyString>() else {
            return Ok(None);
        };
        // PDFFont.char_width prefers CID widths, then Unicode-keyed widths.
        // A custom or malformed metric belongs to normal Python rendering.
        let width = match self.widths.get_item(key)? {
            Some(value) => metric(&value),
            None => match self.widths.get_item(&text)? {
                Some(value) => metric(&value),
                None => Some(self.default_width),
            },
        };
        Ok(width.map(|width| Item::Glyph(width * self.scale, text, cid == 32)))
    }
}

/// Resolve codes, metrics and geometry atomically for one horizontal
/// Identity-H show. None leaves all device and text state to the caller.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(crate) fn bound_cid_glyphs<'py>(
    py: Python<'py>,
    seq: &Bound<'py, PyAny>,
    font: &Bound<'py, PyAny>,
    vertical: bool,
    cache: &Bound<'py, PyDict>,
    remaining: usize,
    matrix: &Bound<'py, PyTuple>,
    pos: &Bound<'py, PyTuple>,
    fontsize: f64,
    scaling: f64,
    charspace: f64,
    wordspace: f64,
    rise: f64,
    dxscale: f64,
    descent: f64,
) -> PyResult<CachedTextPlan<'py>> {
    if vertical || !cache.is_exact_instance_of::<PyDict>() || cache.len() > MAX_RUN_ITEMS {
        return Ok(None);
    }
    let Ok(seq) = seq.cast_exact::<PyList>() else {
        return Ok(None);
    };
    if seq.is_empty() || seq.len() > MAX_RUN_ITEMS {
        return Ok(None);
    }
    let unicode_map = font.getattr(intern!(py, "unicode_map"))?;
    let Ok(unicode) = unicode_map
        .getattr(intern!(py, "cid2unichr"))?
        .cast_into_exact::<PyDict>()
    else {
        return Ok(None);
    };
    let Ok(widths) = font
        .getattr(intern!(py, "widths"))?
        .cast_into_exact::<PyDict>()
    else {
        return Ok(None);
    };
    if unicode.len() > MAX_CID_ENTRIES || widths.len() > MAX_CID_ENTRIES {
        return Ok(None);
    }
    let (Some(default_width), Some(scale)) = (
        metric(&font.getattr(intern!(py, "default_width"))?),
        metric(&font.getattr(intern!(py, "hscale"))?),
    ) else {
        return Ok(None);
    };
    let metrics = CidMetrics {
        unicode,
        widths,
        default_width,
        scale,
    };
    let mut size = 0;
    let mut items = Vec::with_capacity(seq.len());
    let mut pending = HashMap::new();
    let remaining = remaining.min(MAX_RUN_ITEMS - cache.len());
    for item in seq.iter() {
        if let Ok(bytes) = item.cast_exact::<PyBytes>() {
            let bytes = bytes.as_bytes();
            size += bytes.len().min(MAX_RUN_ITEMS + 1);
            if bytes.len() % 2 != 0 || size > MAX_RUN_ITEMS {
                return Ok(None);
            }
            for bytes in bytes.chunks_exact(2) {
                let cid = u16::from_be_bytes([bytes[0], bytes[1]]);
                let Some(Item::Glyph(width, text, space)) = metrics.lookup(cid)? else {
                    return Ok(None);
                };
                if pending.len() < remaining
                    && !pending.contains_key(&cid)
                    && !cache.contains(cid)?
                {
                    pending.insert(cid, (width, text.clone(), space));
                }
                items.push(Item::Glyph(width, text, space));
            }
        } else {
            size += 1;
            let Some(offset) = Item::offset(&item) else {
                return Ok(None);
            };
            if size > MAX_RUN_ITEMS {
                return Ok(None);
            }
            items.push(offset);
        }
    }
    if items.is_empty() {
        return Ok(None);
    }
    let plan = layout(
        py,
        items.into_iter().map(|item| Ok(Some(item))),
        matrix,
        pos,
        fontsize,
        scaling,
        charspace,
        wordspace,
        rise,
        dxscale,
        descent,
    )?;
    let Some(plan) = plan else {
        return Ok(None);
    };
    // Only publish page-local metrics after every glyph has been accepted.
    let added = pending.len();
    for (cid, glyph) in pending {
        cache.set_item(cid, glyph)?;
    }
    Ok(Some((plan, added)))
}

/// Lay out one horizontal text-show operation without mutating its device.
/// Items are either (glyph width, Unicode text, word-space flag) or TJ offsets.
#[pyfunction]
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
    )
}

/// Decode exact two-byte IdentityCMap tokens with existing page-local metrics.
/// A miss or unsupported item declines the whole show without updating the cache.
#[pyfunction]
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
    let glyphs = PyList::empty(py);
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
            glyphs.append((text, tx, ty, advance, (x0, y0, x1, y1), width, height))?;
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
    Ok(Some((x, upright, glyphs)))
}
