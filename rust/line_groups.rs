//! Page-local geometry for the private line grouping path.

use std::cmp::Ordering;
use std::collections::HashMap;
use std::ffi::CStr;
use std::sync::OnceLock;

use pyo3::prelude::*;
use pyo3::types::{PyBool, PyCFunction, PyDict, PyFloat, PyInt, PyList, PyModule, PyTuple, PyType};
use pyo3::{ffi, intern};

const MAX_FRAGMENTS: usize = 262_144;
const MAX_NEIGHBORS: usize = 1024;
const MAX_OWNER_CELLS: usize = 16_384;
const MAX_STRIP_ENTRIES: usize = 262_144;
const MAX_OWNER_CHECKS: usize = 32_000_000;
// Leave room for exact sums and differences of integer inputs.
const MAX_COORDINATE: f64 = (1_u64 << 51) as f64;
// Two integer widths up to 2^26 can be multiplied exactly for area ordering.
const MAX_INTEGER_AREA_COORDINATE: f64 = (1_u64 << 25) as f64;
const MAX_BUCKET: f64 = (1_u64 << 62) as f64;
type GroupIndices = Vec<Vec<usize>>;
type ProfileResult = (GroupIndices, u64, u64);
type Owners = (Vec<(usize, usize)>, Vec<usize>);
type OwnerProfile = (Owners, (usize, usize, usize, usize));

#[derive(Clone, Copy)]
struct Row {
    top: f64,
    bottom: f64,
    left: f64,
    right: f64,
    bucket: i64,
    source_index: i64,
    upright: bool,
    size: f64,
}

impl Row {
    fn x(&self) -> f64 {
        (self.left + self.right) / 2.0
    }

    fn y(&self) -> f64 {
        (self.top + self.bottom) / 2.0
    }

    fn strip(&self) -> i64 {
        ((self.top + self.bottom) / 64.0).floor() as i64
    }
}

#[pyclass(module = "pdfgyeol._native")]
pub(crate) struct LinePage {
    // Keep pointer keys valid for the lifetime of the prepared page.
    _fragments: Py<PyTuple>,
    rows: Vec<Row>,
    by_pointer: HashMap<usize, usize>,
    tolerance: f64,
}

#[derive(Clone, Copy, PartialEq)]
pub(crate) struct Bounds {
    pub(crate) left: f64,
    pub(crate) top: f64,
    pub(crate) right: f64,
    pub(crate) bottom: f64,
}

impl Bounds {
    fn contains(self, x: f64, y: f64) -> bool {
        self.left <= x && x <= self.right && self.top <= y && y <= self.bottom
    }

    fn area(self) -> f64 {
        (self.right - self.left).max(0.0) * (self.bottom - self.top).max(0.0)
    }
}

pub(crate) fn bounds(
    box_: &Bound<'_, PyAny>,
    bbox_type: &Bound<'_, PyType>,
    int_limit: f64,
) -> Option<Bounds> {
    if !box_.get_type().is(bbox_type) {
        return None;
    }
    let py = box_.py();
    let coordinate = |name| {
        let value = box_.getattr(name).ok()?;
        let coordinate = number(&value)?;
        (coordinate.abs() <= int_limit || value.cast_exact::<PyFloat>().is_ok())
            .then_some(coordinate)
    };
    Some(Bounds {
        left: coordinate(intern!(py, "x0"))?,
        top: coordinate(intern!(py, "top"))?,
        right: coordinate(intern!(py, "x1"))?,
        bottom: coordinate(intern!(py, "bottom"))?,
    })
}

pub(crate) fn number(value: &Bound<'_, PyAny>) -> Option<f64> {
    let number = if let Ok(value) = value.cast_exact::<PyFloat>() {
        value.value()
    } else {
        value.cast_exact::<PyInt>().ok()?.extract::<i64>().ok()? as f64
    };
    (number.abs() <= MAX_COORDINATE).then_some(number)
}

fn read_row(
    fragment: &Bound<'_, PyAny>,
    bbox_type: &Bound<'_, PyType>,
    style_type: &Bound<'_, PyType>,
    tolerance: f64,
) -> PyResult<Option<Row>> {
    let py = fragment.py();
    let bbox = fragment.getattr(intern!(py, "bbox"))?;
    let style = fragment.getattr(intern!(py, "style"))?;
    if !bbox.get_type().is(bbox_type) || !style.get_type().is(style_type) {
        return Ok(None);
    }
    let Some(top) = number(&bbox.getattr(intern!(py, "top"))?) else {
        return Ok(None);
    };
    let Some(bottom) = number(&bbox.getattr(intern!(py, "bottom"))?) else {
        return Ok(None);
    };
    let Some(left) = number(&bbox.getattr(intern!(py, "x0"))?) else {
        return Ok(None);
    };
    let Some(right) = number(&bbox.getattr(intern!(py, "x1"))?) else {
        return Ok(None);
    };
    let Some(size) = number(&style.getattr(intern!(py, "size"))?) else {
        return Ok(None);
    };
    let index = fragment.getattr(intern!(py, "source_index"))?;
    let Some(source_index) = index
        .cast_exact::<PyInt>()
        .ok()
        .and_then(|index| index.extract::<i64>().ok())
    else {
        return Ok(None);
    };
    let upright = style.getattr(intern!(py, "upright"))?;
    let Ok(upright) = upright.cast_exact::<pyo3::types::PyBool>() else {
        return Ok(None);
    };
    let center = (top + bottom) / 2.0;
    let bucket = (center / tolerance).floor();
    if !bucket.is_finite() || bucket.abs() >= MAX_BUCKET {
        return Ok(None);
    }
    Ok(Some(Row {
        top,
        bottom,
        left,
        right,
        bucket: bucket as i64,
        source_index,
        upright: upright.is_true(),
        size: size.max(1.0),
    }))
}

#[pyfunction]
pub(crate) fn prepare_line_page(
    fragments: &Bound<'_, PyTuple>,
    tolerance: &Bound<'_, PyAny>,
    types: (Bound<'_, PyType>, Bound<'_, PyType>, Bound<'_, PyType>),
) -> PyResult<Option<LinePage>> {
    let Some(tolerance) = number(tolerance).filter(|v| *v > 0.0) else {
        return Ok(None);
    };
    if fragments.len() > MAX_FRAGMENTS {
        return Ok(None);
    }
    let (fragment_type, bbox_type, style_type) = types;
    let mut rows = Vec::with_capacity(fragments.len());
    let mut by_pointer = HashMap::with_capacity(fragments.len());
    for fragment in fragments.iter_borrowed() {
        if !fragment.get_type().is(&fragment_type) {
            return Ok(None);
        }
        let row = match read_row(&fragment, &bbox_type, &style_type, tolerance) {
            Ok(Some(row)) => row,
            Ok(None) => return Ok(None),
            Err(error)
                if error.is_instance_of::<pyo3::exceptions::PyAttributeError>(fragment.py()) =>
            {
                // An uninitialized slot is handled by the Python path.
                return Ok(None);
            }
            Err(error) => return Err(error),
        };
        by_pointer.insert(fragment.as_ptr() as usize, rows.len());
        rows.push(row);
    }
    Ok(Some(LinePage {
        _fragments: fragments.clone().unbind(),
        rows,
        by_pointer,
        tolerance,
    }))
}

impl LinePage {
    fn row(&self, pointer: usize) -> Option<&Row> {
        self.by_pointer
            .get(&pointer)
            .map(|&index| &self.rows[index])
    }

    fn in_cells<'a>(&'a self, cells: &'a [Bounds]) -> impl Iterator<Item = (usize, &'a Row)> + 'a {
        self.rows.iter().enumerate().filter(move |(_, row)| {
            let (x, y) = (row.x(), row.y());
            cells.iter().any(|cell| cell.contains(x, y))
        })
    }

    fn owner_plan<const PROFILE: bool>(
        &self,
        grids: &Bound<'_, PyList>,
        bbox_type: &Bound<'_, PyType>,
    ) -> Option<OwnerProfile> {
        let mut keys = Vec::new();
        let mut cells = Vec::new();
        let mut strips: HashMap<i64, Vec<usize>> = HashMap::new();
        let mut strip_entries = 0;
        for (table, grid) in grids.iter().enumerate() {
            let grid = grid.cast_exact::<PyList>().ok()?;
            if grid.len() > MAX_OWNER_CELLS - cells.len() {
                return None;
            }
            for (index, box_) in grid.iter().enumerate() {
                let cell = bounds(&box_, bbox_type, MAX_INTEGER_AREA_COORDINATE)?;
                let first = (cell.top / 32.0).floor() as i64;
                let last = (cell.bottom / 32.0).floor() as i64;
                strip_entries += (last - first + 1).max(0) as usize;
                if strip_entries > MAX_STRIP_ENTRIES {
                    return None;
                }
                for strip in first..=last {
                    strips.entry(strip).or_default().push(cells.len());
                }
                keys.push((table, index));
                cells.push((cell, cell.area()));
            }
        }
        if cells.is_empty() {
            return None;
        }
        let mut owners = Vec::with_capacity(self.rows.len());
        let (mut checks, mut assigned, mut multiple, mut ties) = (0, 0, 0, 0);
        for row in &self.rows {
            let Some(candidates) = strips.get(&row.strip()) else {
                owners.push(0);
                continue;
            };
            checks += candidates.len();
            if checks > MAX_OWNER_CHECKS {
                return None;
            }
            let (x, y) = (row.x(), row.y());
            let (mut owner, mut smallest) = (0, f64::INFINITY);
            let (mut matches, mut tied) = (0, 0);
            for &index in candidates {
                let (cell, area) = cells[index];
                if cell.contains(x, y) {
                    if PROFILE {
                        matches += 1;
                    }
                    // Strip insertion order already matches table and cell priority.
                    if area < smallest {
                        owner = index + 1;
                        smallest = area;
                        tied = 1;
                    } else if PROFILE && area == smallest {
                        tied += 1;
                    }
                }
            }
            if PROFILE {
                assigned += usize::from(owner != 0);
                multiple += usize::from(matches > 1);
                ties += usize::from(tied > 1);
            }
            owners.push(owner);
        }
        Some(((keys, owners), (checks, assigned, multiple, ties)))
    }

    fn select(&self, subset: &Bound<'_, PyAny>) -> Option<Vec<&Row>> {
        if let Ok(subset) = subset.cast_exact::<PyList>() {
            if subset.len() > MAX_FRAGMENTS {
                return None;
            }
            subset
                .iter()
                .map(|item| self.row(item.as_ptr() as usize))
                .collect()
        } else {
            let subset = subset.cast_exact::<PyTuple>().ok()?;
            if subset.len() > MAX_FRAGMENTS {
                return None;
            }
            subset
                .iter_borrowed()
                .map(|item| self.row(item.as_ptr() as usize))
                .collect()
        }
    }
}

#[pymethods]
impl LinePage {
    fn label_groups(
        &self,
        label: &Bound<'_, PyAny>,
        bbox_type: &Bound<'_, PyType>,
    ) -> Option<GroupIndices> {
        let cell = bounds(label, bbox_type, MAX_COORDINATE)?;
        let (indices, selected): (Vec<_>, Vec<_>) =
            self.in_cells(std::slice::from_ref(&cell)).unzip();
        let mut groups = group_indices(&selected, self.tolerance);
        for index in groups.iter_mut().flatten() {
            *index = indices[*index];
        }
        Some(groups)
    }

    fn neighbor_indices(
        &self,
        band: &Bound<'_, PyList>,
        label: &Bound<'_, PyAny>,
        bbox_type: &Bound<'_, PyType>,
    ) -> Option<Vec<usize>> {
        if band.len() > MAX_NEIGHBORS {
            return None;
        }
        let label = bounds(label, bbox_type, MAX_COORDINATE)?;
        let mut cells = Vec::with_capacity(band.len());
        for cell in band.iter() {
            let cell = bounds(&cell, bbox_type, MAX_COORDINATE)?;
            if cell != label {
                cells.push(cell);
            }
        }
        if cells.is_empty() {
            return Some(Vec::new());
        }
        Some(self.in_cells(&cells).map(|(index, _)| index).collect())
    }

    fn groups(&self, subset: &Bound<'_, PyAny>) -> Option<GroupIndices> {
        let selected = self.select(subset)?;
        Some(group_indices(&selected, self.tolerance))
    }

    fn fragment_groups<'py>(
        &self,
        subset: &Bound<'py, PyAny>,
    ) -> PyResult<Option<Bound<'py, PyList>>> {
        let Some(selected) = self.select(subset) else {
            return Ok(None);
        };
        let groups = group_indices(&selected, self.tolerance);
        let list = subset.cast_exact::<PyList>().ok();
        let tuple = subset.cast_exact::<PyTuple>().ok();
        let py = subset.py();
        let result = PyList::empty(py);
        for group in groups {
            let fragments = PyList::empty(py);
            for index in group {
                let fragment = match list {
                    Some(items) => items.get_item(index)?,
                    None => tuple
                        .expect("selection accepts exact lists and tuples")
                        .get_item(index)?,
                };
                fragments.append(fragment)?;
            }
            result.append(fragments)?;
        }
        Ok(Some(result))
    }

    fn owners(&self, grids: &Bound<'_, PyList>, bbox_type: &Bound<'_, PyType>) -> Option<Owners> {
        self.owner_plan::<false>(grids, bbox_type)
            .map(|(owners, _)| owners)
    }

    fn profile_owners(
        &self,
        grids: &Bound<'_, PyList>,
        bbox_type: &Bound<'_, PyType>,
    ) -> Option<OwnerProfile> {
        self.owner_plan::<true>(grids, bbox_type)
    }

    // Kept off the production route. The same kernel is timed between
    // the selection and PyO3 result conversion boundaries.
    fn profile_groups(
        &self,
        subset: &Bound<'_, PyAny>,
        clock: &Bound<'_, PyAny>,
    ) -> PyResult<Option<ProfileResult>> {
        let start: u64 = clock.call0()?.extract()?;
        let Some(selected) = self.select(subset) else {
            return Ok(None);
        };
        let selected_at: u64 = clock.call0()?.extract()?;
        let groups = group_indices(&selected, self.tolerance);
        let done: u64 = clock.call0()?.extract()?;
        Ok(Some((
            groups,
            selected_at.saturating_sub(start),
            done.saturating_sub(selected_at),
        )))
    }
}

/// Project the already-resolved stock method. False leaves the original
/// callable to Python, while None is the stock kernel's ordinary decline.
#[pyfunction]
pub(crate) fn project_line_groups(
    method: &Bound<'_, PyAny>,
    subset: &Bound<'_, PyAny>,
    owner: &Bound<'_, PyAny>,
) -> PyResult<Py<PyAny>> {
    let py = method.py();
    let unrecognized = || PyBool::new(py, false).to_owned().into_any().unbind();
    let Ok(method) = method.cast_exact::<PyCFunction>() else {
        return Ok(unrecognized());
    };
    static STOCK: OnceLock<Option<ffi::PyCFunction>> = OnceLock::new();
    let Some(stock) = *STOCK.get_or_init(|| compiled_groups_entry(py)) else {
        return Ok(unrecognized());
    };
    let entry = unsafe { ffi::PyCFunction_GetFunction(method.as_ptr()) };
    if !entry.is_some_and(|function| std::ptr::fn_addr_eq(function, stock)) {
        return Ok(unrecognized());
    }
    // A bound C function keeps its receiver alive for this call.
    let receiver =
        unsafe { Bound::from_borrowed_ptr_or_opt(py, ffi::PyCFunction_GetSelf(method.as_ptr())) };
    let Some(receiver) = receiver.and_then(|value| value.cast_into_exact::<LinePage>().ok()) else {
        return Ok(unrecognized());
    };
    // A descriptor can return a bound method on a temporary LinePage. Its
    // release in the stock call may run effects before Python projects the
    // indices. Admit only a receiver held by the current _Groups instance.
    // The generic dict getter bypasses Python __dict__ descriptors.
    let namespace = unsafe {
        Bound::from_owned_ptr_or_err(
            py,
            ffi::PyObject_GenericGetDict(owner.as_ptr(), std::ptr::null_mut()),
        )
    };
    let Ok(namespace) = namespace else {
        return Ok(unrecognized());
    };
    let Ok(namespace) = namespace.cast_into_exact::<PyDict>() else {
        return Ok(unrecognized());
    };
    // Read the interned field by identity so custom keys cannot run lookup hooks.
    let prepared = intern!(py, "prepared");
    if namespace.len() > 8
        || !namespace
            .iter()
            .any(|(key, stored)| key.is(prepared) && stored.is(&receiver))
    {
        return Ok(unrecognized());
    }
    let page = receiver.try_borrow()?;
    Ok(match page.fragment_groups(subset)? {
        Some(groups) => groups.into_any().unbind(),
        None => py.None(),
    })
}

struct GroupObservers {
    profile: Py<PyCFunction>,
    trace: Py<PyCFunction>,
    monitoring: Option<(Py<PyCFunction>, Py<PyCFunction>)>,
}

#[pyclass(frozen)]
pub(crate) struct LineGroupUnobserved(Option<GroupObservers>);

#[pymethods]
impl LineGroupUnobserved {
    #[new]
    fn new(sys: &Bound<'_, PyModule>) -> Self {
        Self(GroupObservers::from_sys(sys))
    }

    fn __bool__(&self, py: Python<'_>) -> bool {
        // The truth-test slot adds no Python CALL/c_call event to _project.
        self.0
            .as_ref()
            .is_some_and(|observers| observers.inactive(py).unwrap_or(false))
    }
}

impl GroupObservers {
    fn from_sys(sys: &Bound<'_, PyModule>) -> Option<Self> {
        fn getter(module: &Bound<'_, PyModule>, name: &str) -> Option<Py<PyCFunction>> {
            let function = module.dict().get_item(name).ok()??;
            let function = function.cast_into_exact::<PyCFunction>().ok()?;
            // An exact built-in's receiver and method-table name are read-only.
            if unsafe { ffi::PyCFunction_GetSelf(function.as_ptr()) } != module.as_ptr()
                || function.getattr("__name__").ok()?.extract::<&str>().ok()? != name
            {
                return None;
            }
            Some(function.unbind())
        }

        let monitoring = if sys.py().version_info().minor >= 12 {
            let module = sys.dict().get_item("monitoring").ok()??;
            let module = module.cast_into_exact::<PyModule>().ok()?;
            Some((
                getter(&module, "get_events")?,
                getter(&module, "get_local_events")?,
            ))
        } else {
            None
        };
        Some(Self {
            profile: getter(sys, "getprofile")?,
            trace: getter(sys, "gettrace")?,
            monitoring,
        })
    }

    fn inactive(&self, py: Python<'_>) -> PyResult<bool> {
        if !self.profile.bind(py).call0()?.is_none() || !self.trace.bind(py).call0()?.is_none() {
            return Ok(false);
        }
        let Some((events, local)) = &self.monitoring else {
            return Ok(true);
        };
        // Use the actual Python caller, including a live code replacement.
        // These stable-ABI getters neither call Python hooks nor emit a
        // sys._getframe audit event.
        let frame = unsafe { ffi::PyEval_GetFrame() };
        if frame.is_null() {
            return Ok(false);
        }
        let code = unsafe { Bound::from_owned_ptr_or_err(py, ffi::PyFrame_GetCode(frame).cast())? };
        let (events, local) = (events.bind(py), local.bind(py));
        // A returned tool slot can still have local events on CPython 3.12.
        for tool in 0_u8..6 {
            if events.call1((tool,))?.extract::<u32>()? != 0
                || local.call1((tool, &code))?.extract::<u32>()? != 0
            {
                return Ok(false);
            }
        }
        Ok(true)
    }
}

fn compiled_groups_entry(py: Python<'_>) -> Option<ffi::PyCFunction> {
    // This is the native type's method table, which survives Python descriptor
    // replacements. It supplies the C entry installed by PyO3.
    let ty = py.get_type::<LinePage>();
    let mut methods = unsafe { ffi::PyType_GetSlot(ty.as_type_ptr(), ffi::Py_tp_methods) }
        .cast::<ffi::PyMethodDef>();
    if methods.is_null() {
        return None;
    }
    // Py_tp_methods entries and C strings are valid up to the null sentinel
    // for the lifetime of the type. We only store the native code address.
    unsafe {
        while !(*methods).ml_name.is_null() {
            if CStr::from_ptr((*methods).ml_name).to_bytes() == b"groups" {
                return Some((*methods).ml_meth.PyCFunction);
            }
            methods = methods.add(1);
        }
    }
    None
}

fn compare(left: f64, right: f64) -> Ordering {
    // Prepared values are finite. Signed zeros compare equal in Python.
    left.partial_cmp(&right).expect("finite line coordinate")
}

fn median_size(group: &[usize], rows: &[&Row], sizes: &mut Vec<f64>) -> f64 {
    sizes.clear();
    sizes.extend(group.iter().map(|&index| rows[index].size));
    let mid = sizes.len() / 2;
    let even = sizes.len() % 2 == 0;
    let (lower, upper, _) = sizes.select_nth_unstable_by(mid, |a, b| compare(*a, *b));
    if even {
        let lower = lower
            .iter()
            .copied()
            .reduce(f64::max)
            .expect("nonempty half");
        (lower + *upper) / 2.0
    } else {
        *upper
    }
}

struct Run {
    indices: Vec<usize>,
    top: f64,
    left: f64,
}

fn group_indices(rows: &[&Row], tolerance: f64) -> GroupIndices {
    let mut order: Vec<_> = (0..rows.len()).collect();
    order.sort_by(|&a, &b| {
        let (a, b) = (rows[a], rows[b]);
        compare(a.top, b.top)
            .then_with(|| compare(a.left, b.left))
            .then_with(|| a.source_index.cmp(&b.source_index))
    });

    let mut buckets: HashMap<i64, Vec<usize>> = HashMap::new();
    let mut groups: Vec<Vec<usize>> = Vec::new();
    for index in order {
        let row = rows[index];
        let center = row.y();
        let mut best: Option<(usize, f64)> = None;
        for bucket in [row.bucket - 1, row.bucket, row.bucket + 1] {
            if let Some(group_ids) = buckets.get(&bucket) {
                for &id in group_ids {
                    let anchor = rows[groups[id][0]];
                    if (anchor.y() - center).abs() <= tolerance && anchor.upright == row.upright {
                        let distance = (anchor.top - row.top).abs();
                        if best.is_none_or(|(_, prior)| distance < prior) {
                            best = Some((id, distance));
                        }
                    }
                }
            }
        }
        if let Some((id, _)) = best {
            groups[id].push(index);
        } else {
            buckets.entry(row.bucket).or_default().push(groups.len());
            groups.push(vec![index]);
        }
    }

    let mut result = Vec::new();
    let mut sizes = Vec::new();
    for mut group in groups {
        group.sort_by(|&a, &b| {
            compare(rows[a].left, rows[b].left)
                .then_with(|| rows[a].source_index.cmp(&rows[b].source_index))
        });
        let gap = (median_size(&group, rows, &mut sizes) * 1.5).max(8.0);
        let first = rows[group[0]];
        let mut run = Run {
            indices: Vec::new(),
            top: first.top,
            left: first.left,
        };
        let mut right = first.right;
        for index in group {
            let row = rows[index];
            if !run.indices.is_empty() && row.left - right > gap {
                result.push(run);
                run = Run {
                    indices: Vec::new(),
                    top: row.top,
                    left: row.left,
                };
                right = row.right;
            }
            run.indices.push(index);
            if row.top < run.top {
                run.top = row.top;
            }
            if row.right > right {
                right = row.right;
            }
        }
        result.push(run);
    }
    result.sort_by(|a, b| compare(a.top, b.top).then_with(|| compare(a.left, b.left)));
    result.into_iter().map(|run| run.indices).collect()
}
