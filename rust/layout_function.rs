//! Read the code reference visited by an exact CPython function.

use std::ffi::{c_int, c_void};
use std::{mem, ptr};

use pyo3::ffi;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyInt, PyString, PyTuple, PyType};

struct Search {
    code_type: *mut ffi::PyTypeObject,
    code: *mut ffi::PyObject,
}

unsafe extern "C" fn visit(object: *mut ffi::PyObject, arg: *mut c_void) -> c_int {
    // The slot visits borrowed, live objects and forwards our Search pointer.
    let search = unsafe { &mut *arg.cast::<Search>() };
    if unsafe { ffi::Py_IS_TYPE(object, search.code_type) } != 0 {
        if !search.code.is_null() {
            return 1;
        }
        search.code = object;
    }
    0
}

fn function_code<'py>(
    function: &Bound<'py, PyAny>,
    function_type: &Bound<'py, PyType>,
    code_type: &Bound<'py, PyType>,
) -> Option<Bound<'py, PyAny>> {
    if !function.get_type().is(function_type) {
        return None;
    }
    // Only the exact function type supplied by the Python admission check
    // reaches here. PyType_GetSlot is part of the limited API.
    let slot = unsafe { ffi::PyType_GetSlot(function_type.as_type_ptr(), ffi::Py_tp_traverse) };
    if slot.is_null() {
        return None;
    }
    let traverse = unsafe { mem::transmute::<*mut c_void, ffi::traverseproc>(slot) };
    let mut search = Search {
        code_type: code_type.as_type_ptr(),
        code: ptr::null_mut(),
    };
    let stopped = unsafe {
        traverse(
            function.as_ptr(),
            visit,
            (&mut search as *mut Search).cast(),
        )
    };
    if stopped == 0 && !search.code.is_null() {
        // The function still owns this reference, and Python is attached.
        Some(unsafe { Bound::from_borrowed_ptr(function.py(), search.code) })
    } else {
        None
    }
}

#[pyfunction]
pub(crate) fn paint_codes<'py>(
    functions: &Bound<'py, PyTuple>,
    function_type: &Bound<'py, PyType>,
    code_type: &Bound<'py, PyType>,
) -> PyResult<Option<Bound<'py, PyTuple>>> {
    let mut codes = Vec::with_capacity(functions.len());
    for function in functions {
        let Some(code) = function_code(&function, function_type, code_type) else {
            return Ok(None);
        };
        codes.push(code);
    }
    PyTuple::new(functions.py(), codes).map(Some)
}

fn compatible(code: &Bound<'_, PyAny>, template: &Bound<'_, PyAny>) -> PyResult<bool> {
    const PLAIN: i64 = 3; // CO_OPTIMIZED | CO_NEWLOCALS
    const HAS_DOCSTRING: i64 = 0x0400_0000;
    const FUTURE_ANNOTATIONS: i64 = 0x0100_0000;
    let integer = |name| code.getattr(name)?.extract::<i64>();
    let flags = integer("co_flags")?;
    let template_flags = template.getattr("co_flags")?.extract::<i64>()?;
    if flags != template_flags & !FUTURE_ANNOTATIONS
        || integer("co_argcount")? != 1
        || integer("co_kwonlyargcount")? != 0
        || integer("co_posonlyargcount")? != 0
        || integer("co_nlocals")? != 3
        || integer("co_stacksize")? != template.getattr("co_stacksize")?.extract::<i64>()?
        || !code
            .getattr("co_freevars")?
            .cast_exact::<PyTuple>()?
            .is_empty()
        || !code
            .getattr("co_cellvars")?
            .cast_exact::<PyTuple>()?
            .is_empty()
        || !code
            .getattr("co_exceptiontable")?
            .cast_exact::<PyBytes>()?
            .as_bytes()
            .is_empty()
        || !code.getattr("co_code")?.eq(template.getattr("co_code")?)?
    {
        return Ok(false);
    }
    let names = code.getattr("co_names")?.cast_into_exact::<PyTuple>()?;
    let locals = code.getattr("co_varnames")?.cast_into_exact::<PyTuple>()?;
    let constants = code.getattr("co_consts")?.cast_into_exact::<PyTuple>()?;
    let word = |value: Bound<'_, PyAny>, expected: &str| {
        value
            .cast_exact::<PyString>()
            .ok()
            .and_then(|value| value.to_str().ok())
            == Some(expected)
    };
    let number = |value: Bound<'_, PyAny>, expected: i64| {
        value
            .cast_exact::<PyInt>()
            .ok()
            .and_then(|value| value.extract::<i64>().ok())
            == Some(expected)
    };
    if names.len() != 3
        || !word(names.get_item(0)?, "sorted")
        || !word(names.get_item(1)?, "len")
        || !word(names.get_item(2)?, "StatisticsError")
        || locals.len() != 3
        || !word(locals.get_item(0)?, "data")
        || !word(locals.get_item(1)?, "n")
        || !word(locals.get_item(2)?, "i")
        || constants.len()
            != template
                .getattr("co_consts")?
                .cast_exact::<PyTuple>()?
                .len()
    {
        return Ok(false);
    }
    // 3.14 encodes small integers in instructions. The compiler reference
    // above also checks their values in that form.
    const WITH_DOCSTRING: i64 = PLAIN | HAS_DOCSTRING;
    let docstring = constants.get_item(0)?;
    let is_string = docstring.cast_exact::<PyString>().is_ok();
    Ok(match (flags, constants.len()) {
        (PLAIN, 5) => {
            (is_string || docstring.is_none())
                && number(constants.get_item(1)?, 0)
                && word(constants.get_item(2)?, "no median for empty data")
                && number(constants.get_item(3)?, 2)
                && number(constants.get_item(4)?, 1)
        }
        (WITH_DOCSTRING, 2) => {
            is_string && word(constants.get_item(1)?, "no median for empty data")
        }
        // The optimized 3.14 compiler replaces the unused docstring slot.
        (PLAIN, 2) => {
            number(docstring, 0) && word(constants.get_item(1)?, "no median for empty data")
        }
        _ => false,
    })
}

#[pyclass]
pub(crate) struct LayoutMedian {
    function_type: Py<PyType>,
    code_type: Py<PyType>,
    template: Option<Py<PyAny>>,
    checked: Option<Py<PyAny>>,
}

#[pymethods]
impl LayoutMedian {
    #[new]
    fn new(
        reference: &Bound<'_, PyAny>,
        function_type: Bound<'_, PyType>,
        code_type: Bound<'_, PyType>,
    ) -> Self {
        let template = function_code(reference, &function_type, &code_type).map(Bound::unbind);
        Self {
            function_type: function_type.unbind(),
            code_type: code_type.unbind(),
            template,
            checked: None,
        }
    }

    fn matches(&mut self, median: &Bound<'_, PyAny>) -> bool {
        let py = median.py();
        let Some(template) = self.template.as_ref() else {
            return false;
        };
        let Some(code) =
            function_code(median, self.function_type.bind(py), self.code_type.bind(py))
        else {
            return false;
        };
        if self
            .checked
            .as_ref()
            .is_some_and(|checked| checked.bind(py).is(&code))
        {
            return true;
        }
        // Only exact code objects are read. A different code shape declines
        // without invoking the candidate function or its dependencies.
        if compatible(&code, template.bind(py)).unwrap_or(false) {
            self.checked = Some(code.unbind());
            return true;
        }
        false
    }
}
