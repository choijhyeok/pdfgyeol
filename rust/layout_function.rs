//! Read the code reference visited by an exact CPython function.

use std::ffi::{c_int, c_void};
use std::{mem, ptr};

use pyo3::ffi;
use pyo3::prelude::*;
use pyo3::types::PyType;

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

#[pyfunction]
pub(crate) fn layout_function_code<'py>(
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
