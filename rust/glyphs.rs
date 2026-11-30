use pyo3::exceptions::{PyAttributeError, PyOverflowError, PyTypeError};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyFloat, PyInt, PyIterator, PyList, PyString, PyTuple, PyType};

const MAX_BATCH: usize = 1024;
type Constructor<'py> = Bound<'py, PyAny>;
type Constructors<'py> = (
    Constructor<'py>,
    Constructor<'py>,
    Constructor<'py>,
    Constructor<'py>,
);
type PageGeometry = (f64, f64, f64, f64, f64);

pub(crate) fn number<'py>(value: Bound<'py, PyAny>) -> PyResult<Option<Bound<'py, PyAny>>> {
    if value.cast_exact::<PyFloat>().is_ok() {
        return Ok(Some(value));
    }
    if value.cast_exact::<PyInt>().is_ok() {
        let converted = PyFloat::new(value.py(), value.extract::<f64>()?);
        return Ok(Some(converted.into_any()));
    }
    Ok(None)
}

pub(crate) fn numeric_tuple<'py>(
    values: &Bound<'py, PyTuple>,
) -> PyResult<Option<Bound<'py, PyTuple>>> {
    // Exact floats and their tuple are immutable, so no conversion is needed.
    if values
        .iter_borrowed()
        .all(|value| value.cast_exact::<PyFloat>().is_ok())
    {
        return Ok(Some(values.clone()));
    }
    let mut converted = Vec::with_capacity(values.len());
    for value in values.iter() {
        let Some(value) = number(value)? else {
            return Ok(None);
        };
        converted.push(value);
    }
    PyTuple::new(values.py(), converted).map(Some)
}

pub(crate) fn color<'py>(
    raw: &Bound<'py, PyAny>,
    pattern: &Constructor<'py>,
) -> PyResult<Option<Bound<'py, PyAny>>> {
    project_color(raw, pattern, None)
}

fn project_color<'py>(
    raw: &Bound<'py, PyAny>,
    pattern: &Constructor<'py>,
    recent: Option<&mut Option<Bound<'py, PyTuple>>>,
) -> PyResult<Option<Bound<'py, PyAny>>> {
    if let Some(current) = recent.as_ref().and_then(|recent| recent.as_ref()) {
        if raw.is(current) {
            return Ok(Some(raw.clone()));
        }
    }
    let py = raw.py();
    if raw.cast_exact::<PyString>().is_ok() {
        return pattern.call1((raw,)).map(Some);
    }
    if let Ok(values) = raw.cast_exact::<PyTuple>() {
        if values.len() > 4 {
            return Ok(None);
        }
        if values.len() == 1 {
            let name = values.get_item(0)?;
            if name.cast_exact::<PyString>().is_ok() {
                return pattern.call1((name,)).map(Some);
            }
        }
        if values.len() == 2 {
            let name = values.get_item(1)?;
            if name.cast_exact::<PyString>().is_ok() {
                let base = values.get_item(0)?;
                let components = if let Ok(base) = base.cast_exact::<PyTuple>() {
                    if base.len() > 4 {
                        return Ok(None);
                    }
                    numeric_tuple(base)?
                } else {
                    number(base)?
                        .map(|value| PyTuple::new(py, [value]))
                        .transpose()?
                };
                return components
                    .map(|values| pattern.call1((name, values)))
                    .transpose();
            }
        }
        let projected = numeric_tuple(values)?;
        // Only exact float tuples are returned verbatim. Their elements cannot
        // change, and a hit keeps the same Python object as the uncached path.
        // Pattern construction and numeric conversion always follow the usual path.
        if let (Some(recent), Some(projected)) = (recent, projected.as_ref()) {
            if projected.is(values) {
                *recent = Some(values.clone());
            }
        }
        return Ok(projected.map(Bound::into_any));
    }
    number(raw.clone())?
        .map(|value| PyTuple::new(py, [value]).map(Bound::into_any))
        .transpose()
}

/// Build public records from one bounded batch of audited LTChar objects.
#[pyfunction]
pub fn assemble_glyphs<'py>(
    py: Python<'py>,
    glyphs: &Bound<'py, PyList>,
    page_id: &Bound<'py, PyString>,
    number_on_document: &Bound<'py, PyInt>,
    first_index: usize,
    geometry: PageGeometry,
    constructors: Constructors<'py>,
) -> PyResult<Option<Bound<'py, PyList>>> {
    if glyphs.len() > MAX_BATCH {
        return Ok(None);
    }
    let result = PyList::empty(py);
    let accepted = append_glyphs(
        py,
        glyphs.iter(),
        page_id,
        number_on_document,
        first_index,
        geometry,
        &constructors,
        &result,
    )?;
    Ok(accepted.then_some(result))
}

#[allow(clippy::too_many_arguments)]
fn append_glyphs<'py>(
    py: Python<'py>,
    glyphs: impl Iterator<Item = Bound<'py, PyAny>>,
    page_id: &Bound<'py, PyString>,
    number_on_document: &Bound<'py, PyInt>,
    first_index: usize,
    geometry: PageGeometry,
    constructors: &Constructors<'py>,
    result: &Bound<'py, PyList>,
) -> PyResult<bool> {
    let prefix = page_id.to_str()?;
    let (media_x, media_top, height, origin_x, origin_y) = geometry;
    let (bbox, style, fragment, pattern) = constructors;
    let mut stroke_color = None;
    let mut fill_color = None;
    let mut id = format!("{prefix}:c");
    let id_prefix = id.len();
    for (index, glyph) in (first_index..).zip(glyphs) {
        let font = glyph.getattr(intern!(py, "fontname"))?;
        // For audited LTChar, get_text returns this field verbatim.
        let text = glyph.getattr(intern!(py, "_text"))?;
        let upright = glyph.getattr(intern!(py, "upright"))?;
        let matrix = glyph.getattr(intern!(py, "matrix"))?;
        if font.cast_exact::<PyString>().is_err()
            || text.cast_exact::<PyString>().is_err()
            || upright.cast_exact::<PyBool>().is_err()
        {
            return Ok(false);
        }
        let Ok(matrix) = matrix.cast_exact::<PyTuple>() else {
            return Ok(false);
        };
        if matrix.len() != 6 {
            return Ok(false);
        }
        let Some(matrix) = numeric_tuple(matrix)? else {
            return Ok(false);
        };
        let Some(size) = number(glyph.getattr(intern!(py, "size"))?)? else {
            return Ok(false);
        };
        let Some(advance) = number(glyph.getattr(intern!(py, "adv"))?)? else {
            return Ok(false);
        };
        let x0 = glyph.getattr(intern!(py, "x0"))?;
        let x1 = glyph.getattr(intern!(py, "x1"))?;
        let y0 = glyph.getattr(intern!(py, "y0"))?;
        let y1 = glyph.getattr(intern!(py, "y1"))?;
        let (Ok(x0), Ok(x1), Ok(y0), Ok(y1)) = (
            x0.cast_exact::<PyFloat>(),
            x1.cast_exact::<PyFloat>(),
            y0.cast_exact::<PyFloat>(),
            y1.cast_exact::<PyFloat>(),
        ) else {
            return Ok(false);
        };
        // Match pdfplumber's projection and _bbox rebasing in that order.
        let page_x = |x| if media_x == 0.0 { x } else { x + media_x };
        let page_y = |y| (height - y) + media_top;
        let bbox = bbox.call1((
            page_x(x0.value()) - origin_x,
            page_y(y1.value()) - origin_y,
            page_x(x1.value()) - origin_x,
            page_y(y0.value()) - origin_y,
        ))?;
        let state = glyph.getattr(intern!(py, "graphicstate"))?;
        let Some(stroke) = project_color(
            &state.getattr(intern!(py, "scolor"))?,
            pattern,
            Some(&mut stroke_color),
        )?
        else {
            return Ok(false);
        };
        let Some(fill) = project_color(
            &state.getattr(intern!(py, "ncolor"))?,
            pattern,
            Some(&mut fill_color),
        )?
        else {
            return Ok(false);
        };
        let style = style.call1((font, size, upright, stroke, fill))?;
        id.truncate(id_prefix);
        write!(id, "{index:08}").expect("writing to String cannot fail");
        result.append(fragment.call1((
            id.as_str(),
            page_id,
            number_on_document,
            index,
            text,
            bbox,
            style,
            matrix,
            advance,
        ))?)?;
    }
    Ok(true)
}
use std::fmt::Write;

type PageGlyphs<'py> = Option<(Bound<'py, PyList>, Bound<'py, PyList>)>;
type LayoutTypes<'py> = (Bound<'py, PyType>, Bound<'py, PyType>);

fn page_leaves<'py>(
    roots: &Bound<'py, PyAny>,
    types: &LayoutTypes<'py>,
    walk: &Bound<'py, PyAny>,
) -> PyResult<impl Iterator<Item = PyResult<Bound<'py, PyAny>>> + 'py> {
    let mut roots = roots.try_iter()?;
    let (glyph, container) = types.clone();
    let walk = walk.clone();
    // The Python walker retains the parent container while yielding its leaves.
    let mut branch: Option<(Bound<'py, PyAny>, Bound<'py, PyIterator>)> = None;
    Ok(std::iter::from_fn(move || loop {
        if let Some((_, iter)) = branch.as_mut() {
            if let Some(leaf) = iter.next() {
                return Some(leaf);
            }
            branch = None;
        }
        let root = roots.next()?;
        let item = match root {
            Ok(item) => item,
            Err(err) => return Some(Err(err)),
        };
        if item.get_type_ptr() == glyph.as_ptr().cast() {
            return Some(Ok(item));
        }
        match item.is_instance(&container) {
            Ok(false) => return Some(Ok(item)),
            Ok(true) => {
                let children = item
                    .getattr(intern!(item.py(), "_objs"))
                    .and_then(|children| walk.call1((children,)))
                    .and_then(|leaves| leaves.try_iter());
                match children {
                    Ok(leaves) => branch = Some((item, leaves)),
                    Err(err) => return Some(Err(err)),
                }
            }
            Err(err) => return Some(Err(err)),
        }
    }))
}

/// Fold the page root, delegating each nested branch to the existing leaf walker.
/// Non-glyph leaves keep their original order for stock projection and line assembly.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(crate) fn assemble_page_glyphs<'py>(
    py: Python<'py>,
    roots: &Bound<'py, PyAny>,
    types: LayoutTypes<'py>,
    walk: &Bound<'py, PyAny>,
    page: &Bound<'py, PyAny>,
    page_id: &Bound<'py, PyString>,
    geometry: PageGeometry,
    constructors: Constructors<'py>,
) -> PyResult<PageGlyphs<'py>> {
    let fragments = PyList::empty(py);
    let remaining = PyList::empty(py);
    let mut batch = Vec::new();
    let (glyph_type, _) = &types;
    let flush = |batch: &[Bound<'py, PyAny>]| {
        let result = (|| {
            let number = page
                .getattr(intern!(py, "page_number"))?
                .cast_into::<PyInt>()?;
            append_glyphs(
                py,
                batch.iter().cloned(),
                page_id,
                &number,
                fragments.len(),
                geometry,
                &constructors,
                &fragments,
            )
        })();
        match result {
            // Match the existing batch fallback. Iterator and non-glyph errors
            // are outside this handler.
            Err(err)
                if err.is_instance_of::<PyAttributeError>(py)
                    || err.is_instance_of::<PyTypeError>(py)
                    || err.is_instance_of::<PyOverflowError>(py) =>
            {
                Ok(false)
            }
            result => result,
        }
    };
    for leaf in page_leaves(roots, &types, walk)? {
        let leaf = leaf?;
        if leaf.get_type_ptr() == glyph_type.as_ptr().cast() {
            batch.push(leaf);
            if batch.len() == MAX_BATCH {
                if !flush(&batch)? {
                    return Ok(None);
                }
                batch.clear();
            }
        } else if leaf.is_instance(glyph_type)? {
            return Ok(None);
        } else {
            remaining.append(leaf)?;
        }
    }
    if !batch.is_empty() && !flush(&batch)? {
        return Ok(None);
    }
    Ok(Some((fragments, remaining)))
}
