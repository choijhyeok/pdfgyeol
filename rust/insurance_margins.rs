//! Classify completed insurance margin groups without reading page objects.

use std::collections::HashSet;

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList, PyModule, PySet, PyString};

use crate::insurance_headings::{insurance_heading_prefixes, insurance_table_owners};
use crate::insurance_structure::{insurance_outline, insurance_statutes};
use crate::{stock_sys_method, sys_binding};

pub(crate) fn connect(module: &Bound<'_, PyModule>) -> PyResult<()> {
    // The Python package has already loaded insurance when extraction first
    // loads this extension. Leave the Python fallback in place if it has not.
    if let Some(insurance) = loaded_module(module.py(), "pdfgyeol.insurance") {
        let unobserved = module.getattr("_content_cursor_unobserved")?;
        let fold = wrap_pyfunction!(repeated_margins, module)?;
        let headings = wrap_pyfunction!(insurance_heading_prefixes, module)?;
        let tables = wrap_pyfunction!(insurance_table_owners, module)?;
        let statutes = wrap_pyfunction!(insurance_statutes, module)?;
        let outline = wrap_pyfunction!(insurance_outline, module)?;
        insurance
            .dict()
            .set_item("_native_margins", (&unobserved, fold))?;
        insurance
            .dict()
            .set_item("_native_heading_prefixes", (&unobserved, headings))?;
        insurance
            .dict()
            .set_item("_native_table_owners", (&unobserved, tables))?;
        insurance
            .dict()
            .set_item("_native_statutes", (&unobserved, statutes))?;
        insurance
            .dict()
            .set_item("_native_outline", (&unobserved, outline))?;
    }
    Ok(())
}

fn loaded_module<'py>(py: Python<'py>, name: &str) -> Option<Bound<'py, PyModule>> {
    sys_binding(py, c"modules")?
        .cast_into_exact::<PyDict>()
        .ok()?
        .get_item(name)
        .ok()??
        .cast_into_exact::<PyModule>()
        .ok()
}

#[pyfunction]
fn repeated_margins<'py>(
    py: Python<'py>,
    groups: &Bound<'py, PyDict>,
    any: &Bound<'py, PyAny>,
) -> PyResult<Option<Bound<'py, PySet>>> {
    if !loaded_module(py, "builtins")
        .and_then(|builtins| stock_sys_method(&builtins, "any"))
        .is_some_and(|stock| stock.is(any))
    {
        return Ok(None);
    }

    let result = PySet::empty(py)?;
    let mut pages = Vec::new();
    let mut numbers = HashSet::new();
    for (_, group) in groups.iter() {
        let Ok(group) = group.cast_exact::<PyDict>() else {
            return Ok(None);
        };
        pages.clear();
        numbers.clear();
        for (number, lines) in group.iter() {
            let Ok(number) = number.cast_exact::<PyInt>() else {
                return Ok(None);
            };
            let Ok(number) = number.extract::<i64>() else {
                return Ok(None);
            };
            if group.len() > 1 {
                numbers.insert(number);
                pages.push((number, lines));
            }
        }
        for (number, lines) in &pages {
            if ![-2, -1, 1, 2].into_iter().any(|shift| {
                number
                    .checked_add(shift)
                    .is_some_and(|neighbor| numbers.contains(&neighbor))
            }) {
                continue;
            }
            let Ok(lines) = lines.cast_exact::<PyList>() else {
                return Ok(None);
            };
            // Insert only exact strings and in the original dict/list order.
            // On a decline no user-defined hash or comparison has run.
            for line in lines.iter() {
                let Ok(line) = line.cast_exact::<PyString>() else {
                    return Ok(None);
                };
                result.add(line)?;
            }
        }
    }
    Ok(Some(result))
}
