//! Select a gutter from the final line and table-region geometry.

use crate::line_groups::{bounds, number, Bounds};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyInt, PyList, PyType};

const MAX_ITEMS: usize = 4096;

struct Item {
    box_: Bounds,
    size: f64,
}

struct Side {
    count: i32,
    support: i32,
    top: f64,
    bottom: f64,
    edge: f64,
}

impl Side {
    fn new(edge: f64) -> Self {
        Self {
            count: 0,
            support: 0,
            top: f64::INFINITY,
            bottom: f64::NEG_INFINITY,
            edge,
        }
    }

    fn add(&mut self, item: &Item) {
        self.count += 1;
        self.support += if item.size == 0.0 { 3 } else { 1 };
        self.top = self.top.min(item.box_.top);
        self.bottom = self.bottom.max(item.box_.bottom);
    }
}

fn median_size(sizes: &mut [f64]) -> f64 {
    if sizes.is_empty() {
        return 10.0;
    }
    let even = sizes.len() % 2 == 0;
    let (lower, upper, _) = sizes.select_nth_unstable_by(sizes.len() / 2, f64::total_cmp);
    if even {
        (lower.iter().copied().fold(f64::NEG_INFINITY, f64::max) + *upper) / 2.0
    } else {
        *upper
    }
}

fn select(items: &[Item], minimum: i64) -> Option<f64> {
    let lo = items
        .iter()
        .map(|i| i.box_.left)
        .fold(f64::INFINITY, f64::min);
    let hi = items
        .iter()
        .map(|i| i.box_.right)
        .fold(f64::NEG_INFINITY, f64::max);
    let width = hi - lo;
    if width <= 0.0 {
        return None;
    }
    let mut boundaries: Vec<_> = items
        .iter()
        .flat_map(|i| [i.box_.left, i.box_.right])
        .collect();
    boundaries.sort_unstable_by(f64::total_cmp);
    boundaries.dedup_by(|a, b| *a == *b);
    let start = lo + width * 0.25;
    let end = hi - width * 0.25;
    let cuts: Vec<_> = boundaries
        .windows(2)
        .map(|pair| (pair[0] + pair[1]) / 2.0)
        .filter(|&x| start < x && x < end)
        .collect();
    let count = items.len() as i32;
    let max_cross = (f64::from(count) * 0.15).max(2.0);
    let mut sizes = Vec::new();
    let mut best = None;
    for &x in cuts.iter().step_by((cuts.len() / 256).max(1)) {
        let mut left = Side::new(f64::NEG_INFINITY);
        let mut right = Side::new(f64::INFINITY);
        for item in items {
            if item.box_.right <= x {
                left.add(item);
                left.edge = left.edge.max(item.box_.right);
            }
            if item.box_.left >= x {
                right.add(item);
                right.edge = right.edge.min(item.box_.left);
            }
        }
        let cross = count - left.count - right.count;
        let support = left.support.min(right.support);
        let gap = right.edge - left.edge;
        if i64::from(support) < minimum || f64::from(cross) > max_cross || gap < 8.0 {
            continue;
        }
        sizes.clear();
        for item in items.iter().filter(|item| item.size != 0.0) {
            if item.box_.right <= x {
                sizes.push(item.size);
            }
            if item.box_.left >= x {
                sizes.push(item.size);
            }
        }
        let size = median_size(&mut sizes);
        let overlap = left.bottom.min(right.bottom) - left.top.max(right.top);
        if gap < size || overlap < size {
            continue;
        }
        let quality = (
            f64::from(support - 2 * cross) + gap / width,
            -(x - (lo + hi) / 2.0).abs(),
        );
        if best.is_none_or(|(score, _)| quality > score) {
            best = Some((quality, x));
        }
    }
    best.map(|(_, x)| x)
}

/// Python has checked the current field accessors and calculation dependencies.
/// The outer None declines; a single-element tuple reports an accepted calculation.
#[pyfunction]
pub(crate) fn gutter_cut(
    items: &Bound<'_, PyList>,
    minimum: &Bound<'_, PyAny>,
    item_type: &Bound<'_, PyType>,
    bbox_type: &Bound<'_, PyType>,
) -> Option<(Option<f64>,)> {
    let minimum: i64 = minimum.cast_exact::<PyInt>().ok()?.extract().ok()?;
    if minimum <= 0 || items.len() > MAX_ITEMS {
        return None;
    }
    if items.len() < 2 {
        return Some((None,));
    }
    let py = items.py();
    let mut geometry = Vec::with_capacity(items.len());
    for item in items.iter() {
        if !item.get_type().is(item_type) {
            return None;
        }
        let box_ = bounds(
            &item.getattr(intern!(py, "bbox")).ok()?,
            bbox_type,
            f64::INFINITY,
        )?;
        let size = number(&item.getattr(intern!(py, "size")).ok()?)?;
        geometry.push(Item { box_, size });
    }
    Some((select(&geometry, minimum),))
}
