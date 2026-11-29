//! Page-local geometry for the private line grouping path.

use std::cmp::Ordering;
use std::collections::HashMap;

use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyFloat, PyInt, PyList, PyTuple, PyType};

const MAX_FRAGMENTS: usize = 262_144;
const MAX_NEIGHBORS: usize = 1024;
// Leave room for exact sums and differences of integer inputs.
const MAX_COORDINATE: f64 = (1_u64 << 51) as f64;
const MAX_BUCKET: f64 = (1_u64 << 62) as f64;
type GroupIndices = Vec<Vec<usize>>;
type ProfileResult = (GroupIndices, u64, u64);

#[derive(Clone, Copy)]
struct Row {
    top: f64,
    left: f64,
    right: f64,
    center: f64,
    bucket: i64,
    source_index: i64,
    upright: bool,
    size: f64,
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
struct Bounds {
    left: f64,
    top: f64,
    right: f64,
    bottom: f64,
}

impl Bounds {
    fn contains(self, x: f64, y: f64) -> bool {
        self.left <= x && x <= self.right && self.top <= y && y <= self.bottom
    }
}

fn bounds(box_: &Bound<'_, PyAny>, bbox_type: &Bound<'_, PyType>) -> Option<Bounds> {
    if !box_.get_type().is(bbox_type) {
        return None;
    }
    let py = box_.py();
    Some(Bounds {
        left: number(&box_.getattr(intern!(py, "x0")).ok()?)?,
        top: number(&box_.getattr(intern!(py, "top")).ok()?)?,
        right: number(&box_.getattr(intern!(py, "x1")).ok()?)?,
        bottom: number(&box_.getattr(intern!(py, "bottom")).ok()?)?,
    })
}

fn number(value: &Bound<'_, PyAny>) -> Option<f64> {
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
        left,
        right,
        center,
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
            let x = (row.left + row.right) / 2.0;
            cells.iter().any(|cell| cell.contains(x, row.center))
        })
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
        let cell = bounds(label, bbox_type)?;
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
        let label = bounds(label, bbox_type)?;
        let mut cells = Vec::with_capacity(band.len());
        for cell in band.iter() {
            let cell = bounds(&cell, bbox_type)?;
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
        let mut best: Option<(usize, f64)> = None;
        for bucket in [row.bucket - 1, row.bucket, row.bucket + 1] {
            if let Some(group_ids) = buckets.get(&bucket) {
                for &id in group_ids {
                    let anchor = rows[groups[id][0]];
                    if (anchor.center - row.center).abs() <= tolerance
                        && anchor.upright == row.upright
                    {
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
