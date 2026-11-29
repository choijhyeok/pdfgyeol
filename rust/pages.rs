//! Lazy page-tree traversal and execution of a resolved Form invocation.

use pyo3::exceptions::PyKeyError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyIterator, PyList, PySet, PyTuple};

struct Branch {
    kids: Py<PyIterator>,
    inherited_from: Py<PyDict>,
}

#[pyclass(module = "pdfgyeol._native")]
pub(crate) struct PageTree {
    branches: Vec<Branch>,
    seen: Py<PySet>,
    page_class: Py<PyAny>,
    branch_type: Py<PyAny>,
    leaf_type: Py<PyAny>,
}

type Leaf<'py> = (Bound<'py, PyAny>, Bound<'py, PyDict>);

#[pymethods]
impl PageTree {
    #[new]
    fn new(
        py: Python<'_>,
        root: Py<PyAny>,
        catalog: Py<PyDict>,
        page_class: Py<PyAny>,
        branch_type: Py<PyAny>,
        leaf_type: Py<PyAny>,
    ) -> PyResult<Self> {
        Ok(Self {
            branches: vec![Branch {
                kids: PyIterator::from_object(PyTuple::new(py, [root])?.as_any())?.unbind(),
                inherited_from: catalog,
            }],
            seen: PySet::empty(py)?.unbind(),
            page_class,
            branch_type,
            leaf_type,
        })
    }

    fn next_page<'py>(
        &mut self,
        py: Python<'py>,
        resolve_node: &Bound<'py, PyAny>,
        list_value: &Bound<'py, PyAny>,
        strict: bool,
    ) -> PyResult<Option<Leaf<'py>>> {
        while let Some(branch) = self.branches.last() {
            let Some(node) = branch.kids.bind(py).clone().next() else {
                self.branches.pop();
                continue;
            };
            // The same document resolves one node, with its normal cache and
            // xref precedence. The bridge returns a shallow copy for inheritance.
            let (id, attrs): Leaf<'_> = resolve_node.call1((node?,))?.extract()?;
            if self.seen.bind(py).contains(&id)? {
                continue;
            }
            self.seen.bind(py).add(&id)?;
            for (key, value) in branch.inherited_from.bind(py).iter() {
                if self
                    .page_class
                    .bind(py)
                    .getattr("INHERITABLE_ATTRS")?
                    .contains(&key)?
                    && !attrs.contains(&key)?
                {
                    attrs.set_item(key, value)?;
                }
            }
            let kind = attrs.get_item("Type")?;
            let kind = if !strict && kind.as_ref().is_none_or(Bound::is_none) {
                attrs.get_item("type")?
            } else {
                kind
            };
            let Some(kind) = kind else {
                continue;
            };
            if kind.is(self.branch_type.bind(py)) {
                if let Some(kids) = attrs.get_item("Kids")? {
                    let kids = list_value.call1((kids,))?;
                    self.branches.push(Branch {
                        kids: PyIterator::from_object(&kids)?.unbind(),
                        inherited_from: attrs.unbind(),
                    });
                }
            } else if kind.is(self.leaf_type.bind(py)) {
                return Ok(Some((id, attrs)));
            }
        }
        Ok(None)
    }

    fn visits(&self, py: Python<'_>) -> usize {
        self.seen.bind(py).len()
    }
}

#[pyfunction]
pub(crate) fn execute_xobject(
    py: Python<'_>,
    interpreter: &Bound<'_, PyAny>,
    name: &Bound<'_, PyAny>,
    stream_value: &Bound<'_, PyAny>,
    form_type: &Bound<'_, PyAny>,
    mult_matrix: &Bound<'_, PyAny>,
) -> PyResult<bool> {
    let map = interpreter.getattr("xobjmap")?;
    let target = map
        .get_item(name)
        .and_then(|value| stream_value.call1((value,)));
    let stream = match target {
        Ok(stream) => stream,
        Err(error) if error.is_instance_of::<PyKeyError>(py) => {
            interpreter.call_method1("_missing_xobject", (name, error.value(py)))?;
            return Ok(false);
        }
        Err(error) => return Err(error),
    };
    let subtype = stream.call_method1("get", ("Subtype",))?;
    if !subtype.is(form_type) || !stream.contains("BBox")? {
        // Fallback consumes this same target. Looking it up again could
        // repeat a reference or custom resource callback.
        interpreter.call_method1("_render_other_xobject", (name, stream, subtype))?;
        return Ok(false);
    }

    let child = interpreter.call_method0("subinterp")?;
    let (bbox, matrix, resources): (Bound<PyAny>, Bound<PyAny>, Bound<PyAny>) = interpreter
        .call_method1("_form_parts", (&stream,))?
        .extract()?;
    let device = interpreter.getattr("device")?;
    device.call_method1("begin_figure", (name, bbox, &matrix))?;
    let ctm = mult_matrix.call1((matrix, interpreter.getattr("ctm")?))?;
    let kwargs = PyDict::new(py);
    kwargs.set_item("ctm", ctm)?;
    let streams = PyList::new(py, [stream])?;
    child.call_method("render_contents", (resources, streams), Some(&kwargs))?;
    interpreter
        .getattr("device")?
        .call_method1("end_figure", (name,))?;
    Ok(true)
}
