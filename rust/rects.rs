use pyo3::exceptions::PyNameError;
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyIterator, PyList, PyString, PyTuple};

const MAX_ITEMS: usize = 32;

fn plain_number(value: &Bound<'_, PyAny>) -> bool {
    value.cast_exact::<PyFloat>().is_ok()
        || value.cast_exact::<PyInt>().is_ok()
        || value.cast_exact::<PyBool>().is_ok()
}

// Inspect only exact built-ins. In particular, reject custom dict keys before
// a keyed read could invoke their equality method.
fn plain_value(value: &Bound<'_, PyAny>, depth: usize) -> bool {
    if value.is_none() || plain_number(value) || value.cast_exact::<PyString>().is_ok() {
        return true;
    }
    if depth == 0 {
        return false;
    }
    if let Ok(items) = value.cast_exact::<PyTuple>() {
        return items.len() <= MAX_ITEMS && items.iter().all(|item| plain_value(&item, depth - 1));
    }
    if let Ok(items) = value.cast_exact::<PyList>() {
        return items.len() <= MAX_ITEMS && items.iter().all(|item| plain_value(&item, depth - 1));
    }
    false
}

fn plain_row(row: &Bound<'_, PyDict>) -> bool {
    let mut edges = 0;
    for (key, value) in row.iter() {
        let Ok(key) = key.cast_exact::<PyString>() else {
            return false;
        };
        match key.to_str() {
            Ok("x0" | "top" | "x1" | "bottom") => {
                if !plain_number(&value) {
                    return false;
                }
                edges += 1;
            }
            Ok("linewidth") if !plain_number(&value) => return false,
            Ok(
                "pts" | "path" | "dash" | "stroke" | "fill" | "evenodd" | "stroking_color"
                | "non_stroking_color",
            ) if !plain_value(&value, 3) => {
                return false;
            }
            Err(_) => return false,
            _ => (),
        }
    }
    edges == 4
}

fn lookup<'py>(
    scope: &Bound<'py, PyDict>,
    builtins: &Bound<'py, PyDict>,
    name: &Bound<'py, PyString>,
) -> PyResult<Bound<'py, PyAny>> {
    if let Some(value) = scope.get_item(name)? {
        return Ok(value);
    }
    if let Some(value) = builtins.get_item(name)? {
        return Ok(value);
    }
    let error = PyNameError::new_err(format!("name '{}' is not defined", name.to_str()?));
    error.value(scope.py()).setattr("name", name)?;
    Err(error)
}

type Binding<'py> = (Bound<'py, PyString>, Bound<'py, PyAny>);
type Namespaces<'py> = (Bound<'py, PyDict>, Bound<'py, PyDict>);
type PendingRect<'py> = Option<Bound<'py, PyTuple>>;

/// Consume the existing rect iterator. Return the first declined object with
/// its original index and leave the iterator immediately after that object.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(crate) fn assemble_rects<'py>(
    py: Python<'py>,
    rows: &Bound<'py, PyIterator>,
    page_id: &Bound<'py, PyString>,
    number: &Bound<'py, PyInt>,
    origin: &Bound<'py, PyTuple>,
    output: &Bound<'py, PyList>,
    namespaces: Namespaces<'py>,
    bindings: Vec<Binding<'py>>,
) -> PyResult<PendingRect<'py>> {
    let prefix = page_id.to_str()?;
    let empty = PyTuple::empty(py);
    let (scope, builtins) = &namespaces;
    let get_name = |name: &Bound<'py, PyString>| lookup(scope, builtins, name);
    for entry in rows {
        // Python supplies its original enumerate iterator and uses that same
        // iterator when the fast path declines at a rectangle boundary.
        let entry = entry?.cast_into::<PyTuple>()?;
        let item = entry.get_item(1)?;
        let Ok(row) = item.cast_exact::<PyDict>() else {
            return Ok(Some(entry));
        };
        if !plain_row(row) {
            return Ok(Some(entry));
        }
        for (name, expected) in &bindings {
            if !scope
                .get_item(name)?
                .is_some_and(|value| value.is(expected))
            {
                return Ok(Some(entry));
            }
        }

        // From here onward, keep each live lookup at its original step. A
        // constructor or helper may change a later field. Propagate failures
        // from this section rather than asking Python to replay the rectangle.
        let dash = row
            .get_item(intern!(py, "dash"))?
            .unwrap_or_else(|| py.None().into_bound(py));
        let factory = get_name(intern!(py, "VectorEvidence"))?;
        let kwargs = PyDict::new(py);
        let index = entry.get_item(0)?;
        let offset: usize = index.extract()?;
        kwargs.set_item(intern!(py, "id"), format!("{prefix}:rect{offset:08}"))?;
        kwargs.set_item(intern!(py, "page_id"), page_id)?;
        kwargs.set_item(intern!(py, "page_number"), number)?;
        kwargs.set_item(intern!(py, "source_index"), index)?;
        kwargs.set_item(intern!(py, "kind"), intern!(py, "rect"))?;
        kwargs.set_item(
            intern!(py, "bbox"),
            get_name(intern!(py, "_bbox"))?.call1((row, origin))?,
        )?;
        let points = get_name(intern!(py, "_points"))?;
        let points_data = row
            .get_item(intern!(py, "pts"))?
            .unwrap_or_else(|| empty.clone().into_any());
        kwargs.set_item(intern!(py, "points"), points.call1((points_data, origin))?)?;
        kwargs.set_item(
            intern!(py, "path"),
            get_name(intern!(py, "_vector_path"))?.call1((row, origin))?,
        )?;
        let float = get_name(intern!(py, "float"))?;
        let width = match row.get_item(intern!(py, "linewidth"))? {
            Some(value) => float.call1((value,))?,
            None => float.call1((0,))?,
        };
        kwargs.set_item(intern!(py, "line_width"), width)?;
        for (key, parameter) in [
            (intern!(py, "stroke"), intern!(py, "stroke")),
            (intern!(py, "fill"), intern!(py, "fill")),
            (intern!(py, "evenodd"), intern!(py, "even_odd")),
        ] {
            let boolean = get_name(intern!(py, "bool"))?;
            let flag = match row.get_item(key)? {
                Some(value) => boolean.call1((value,))?,
                None => boolean.call1((false,))?,
            };
            kwargs.set_item(parameter, flag)?;
        }
        for key in [
            intern!(py, "stroking_color"),
            intern!(py, "non_stroking_color"),
        ] {
            let color = get_name(intern!(py, "_color"))?;
            let raw = row
                .get_item(key)?
                .unwrap_or_else(|| py.None().into_bound(py));
            kwargs.set_item(key, color.call1((raw,))?)?;
        }
        kwargs.set_item(
            intern!(py, "dash"),
            get_name(intern!(py, "_vector_dash"))?.call1((dash,))?,
        )?;
        output.append(factory.call(&empty, Some(&kwargs))?)?;
    }
    Ok(None)
}
