use pyo3::prelude::*;
use pyo3::types::{PyFloat, PyInt, PyList, PyString, PyTuple};

type Point = (f64, f64);
type Matrix = (f64, f64, f64, f64, f64, f64);
type Bounds = (f64, f64, f64, f64);
type StraightLine = (Point, Point, Bounds, f64, f64);

// pdfminer's get_bound starts with these finite sentinels. Defer coordinates
// at or beyond them to retain its clipping and exact numeric types.
const BOUND_LIMIT: f64 = i32::MAX as f64;

fn point(segment: &Bound<'_, PyTuple>) -> Option<Point> {
    let x = segment.get_item(1).ok()?;
    let y = segment.get_item(2).ok()?;
    Some((
        x.cast_exact::<PyFloat>().ok()?.value(),
        y.cast_exact::<PyFloat>().ok()?.value(),
    ))
}

fn coefficient(value: Bound<'_, PyAny>) -> Option<f64> {
    if let Ok(value) = value.cast_exact::<PyFloat>() {
        return Some(value.value());
    }
    let value = value.cast_exact::<PyInt>().ok()?.extract::<i64>().ok()?;
    (value.unsigned_abs() <= 1 << 53).then_some(value as f64)
}

/// Project one direct closed path, leaving all painting to the original device.
#[pyfunction]
pub fn closed_rectangle<'py>(
    matrix: &Bound<'py, PyAny>,
    path: &Bound<'py, PyList>,
) -> PyResult<Option<(Bounds, Bound<'py, PyList>)>> {
    let Some(matrix) = matrix.cast_exact::<PyTuple>().ok().filter(|m| m.len() == 6) else {
        return Ok(None);
    };
    let mut coefficients = [0.0; 6];
    for (slot, value) in coefficients.iter_mut().zip(matrix) {
        let Some(value) = coefficient(value).filter(|value| value.is_finite()) else {
            return Ok(None);
        };
        *slot = value;
    }
    let [a, b, c, d, e, f] = coefficients;
    let len = path.len();
    if !(5..=6).contains(&len) {
        return Ok(None);
    }
    let mut points = [(0.0, 0.0); 5];
    let mut operators = Vec::with_capacity(len);
    for (index, segment) in path.iter().enumerate() {
        let Ok(segment) = segment.cast_exact::<PyTuple>() else {
            return Ok(None);
        };
        let expected = if index == 0 {
            "m"
        } else if index == len - 1 {
            "h"
        } else {
            "l"
        };
        if segment.len() != if expected == "h" { 1 } else { 3 } {
            return Ok(None);
        }
        let Ok(operator) = segment.get_item(0)?.cast_into_exact::<PyString>() else {
            return Ok(None);
        };
        if operator.to_str().ok() != Some(expected) {
            return Ok(None);
        }
        operators.push(operator);
        if expected != "h" {
            let Some((x, y)) = point(segment) else {
                return Ok(None);
            };
            let projected = (a * x + c * y + e, b * x + d * y + f);
            if ![projected.0, projected.1]
                .iter()
                .all(|v| v.abs() < BOUND_LIMIT)
            {
                return Ok(None);
            }
            points[index] = projected;
        }
    }
    let [(x0, y0), (x1, y1), (x2, y2), (x3, y3), last] = points;
    if (len == 6 && last != (x0, y0)) || x0 == x2 || y0 == y2 {
        return Ok(None);
    }
    if !((x0 == x1 && y1 == y2 && x2 == x3 && y3 == y0)
        || (y0 == y1 && x1 == x2 && y2 == y3 && x3 == x0))
    {
        return Ok(None);
    }
    // The stock predicate discards a redundant closing point but retains
    // every original operator in the transformed path supplied to LTRect.
    let result = PyList::empty(path.py());
    for ((x, y), operator) in points.into_iter().zip(&operators[..len - 1]) {
        result.append((operator, (x, y)))?;
    }
    result.append((&operators[len - 1],))?;
    Ok(Some(((x0, y0, x2, y2), result)))
}

fn bounds(first: f64, last: f64) -> (f64, f64) {
    // get_bound retains its first point on ties, including signed zero.
    (
        if last < first { last } else { first },
        if last > first { last } else { first },
    )
}

/// Project both endpoints and compute the bounds of one line before painting it.
#[pyfunction]
pub fn straight_line(
    matrix: Matrix,
    start: &Bound<'_, PyTuple>,
    end: &Bound<'_, PyTuple>,
) -> Option<StraightLine> {
    let (a, b, c, d, e, f) = matrix;
    // Keep Python's multiply/add order. Both operands from m/l are floats.
    let project = |(x, y)| (a * x + c * y + e, b * x + d * y + f);
    let first = project(point(start)?);
    let last = project(point(end)?);
    if ![first.0, first.1, last.0, last.1]
        .iter()
        .all(|value| value.abs() < BOUND_LIMIT)
    {
        return None;
    }
    let (x0, x1) = bounds(first.0, last.0);
    let (y0, y1) = bounds(first.1, last.1);
    Some((first, last, (x0, y0, x1, y1), x1 - x0, y1 - y0))
}
