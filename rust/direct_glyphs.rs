//! Bounded ordered groups of already positioned glyphs. Each group is a leaf
//! in the private layout walk, alongside the real figures, paths and images.

use std::fmt::Write;

use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList, PyString, PyTuple};
use pyo3::{PyTraverseError, PyVisit};

use crate::glyphs::{self, Constructors, PageGeometry};
use crate::text::{self, Glyph, TextMetrics};

const BATCH_TARGET: usize = 1024;

type GlyphSource<'py> = (
    Bound<'py, PyAny>,
    Bound<'py, PyAny>,
    Bound<'py, PyAny>,
    Bound<'py, PyAny>,
    Bound<'py, PyAny>,
);

struct Positioned {
    text: Py<PyString>,
    tx: f64,
    ty: f64,
    advance: f64,
    bbox: (f64, f64, f64, f64),
    width: f64,
    height: f64,
}

struct Run {
    end: usize,
    font: Py<PyAny>,
    state: Py<PyAny>,
    ncs: Py<PyAny>,
    matrix: Py<PyTuple>,
    mcid: Py<PyAny>,
    tag: Py<PyAny>,
    upright: bool,
}

struct Tag {
    glyph: usize,
    mcid: Py<PyAny>,
    name: Py<PyAny>,
}

#[pyclass(module = "pdfgyeol._native")]
#[derive(Default)]
pub(crate) struct GlyphBatch {
    glyphs: Vec<Positioned>,
    runs: Vec<Run>,
    tag_updates: Vec<Tag>,
}

impl GlyphBatch {
    fn record<'py>(
        &mut self,
        matrix: &Bound<'py, PyTuple>,
        (font, state, ncs, mcid, tag): GlyphSource<'py>,
        position: impl FnOnce(
            &mut dyn FnMut(Glyph<'py>) -> PyResult<()>,
        ) -> PyResult<Option<(f64, bool)>>,
    ) -> PyResult<Option<f64>> {
        let start = self.glyphs.len();
        if start >= BATCH_TARGET {
            return Ok(None);
        }
        let end = position(&mut |g| {
            self.glyphs.push(Positioned {
                text: g.text.unbind(),
                tx: g.tx,
                ty: g.ty,
                advance: g.advance,
                bbox: g.bbox,
                width: g.width,
                height: g.height,
            });
            Ok(())
        });
        match end {
            Ok(Some((x, upright))) => {
                if self.glyphs.len() != start {
                    self.runs.push(Run {
                        end: self.glyphs.len(),
                        font: font.unbind(),
                        state: state.unbind(),
                        ncs: ncs.unbind(),
                        matrix: matrix.clone().unbind(),
                        mcid: mcid.unbind(),
                        tag: tag.unbind(),
                        upright,
                    });
                }
                Ok(Some(x))
            }
            other => {
                self.glyphs.truncate(start);
                other.map(|_| None)
            }
        }
    }
}

#[pymethods]
impl GlyphBatch {
    #[new]
    fn new() -> Self {
        Self::default()
    }

    fn __len__(&self) -> usize {
        self.glyphs.len()
    }

    fn appendable(&self) -> bool {
        self.glyphs.len() < BATCH_TARGET
    }

    fn runs(&self) -> usize {
        self.runs.len()
    }

    fn add<'py>(
        &mut self,
        items: &Bound<'py, PyList>,
        matrix: &Bound<'py, PyTuple>,
        pos: &Bound<'py, PyTuple>,
        metrics: TextMetrics,
        source: GlyphSource<'py>,
    ) -> PyResult<Option<f64>> {
        self.record(matrix, source, |emit| {
            text::position_items(items, matrix, pos, metrics, emit)
        })
    }

    fn add_cached<'py>(
        &mut self,
        seq: &Bound<'py, PyAny>,
        cache: &Bound<'py, PyDict>,
        matrix: &Bound<'py, PyTuple>,
        pos: &Bound<'py, PyTuple>,
        metrics: TextMetrics,
        source: GlyphSource<'py>,
    ) -> PyResult<Option<f64>> {
        self.record(matrix, source, |emit| {
            text::position_cached(seq, cache, matrix, pos, metrics, emit)
        })
    }

    fn tag_last(&mut self, mcid: Py<PyAny>, tag: Py<PyAny>) {
        if let Some(glyph) = self.glyphs.len().checked_sub(1) {
            if self
                .tag_updates
                .last()
                .is_some_and(|update| update.glyph == glyph)
            {
                self.tag_updates.pop();
            }
            self.tag_updates.push(Tag {
                glyph,
                mcid,
                name: tag,
            });
        }
    }

    fn assemble<'py>(
        &self,
        py: Python<'py>,
        page_id: &Bound<'py, PyString>,
        number: &Bound<'py, PyInt>,
        first_index: usize,
        geometry: PageGeometry,
        constructors: Constructors<'py>,
    ) -> PyResult<Option<Bound<'py, PyList>>> {
        let (bbox, style, fragment, pattern) = constructors;
        // Check the current graphics snapshots before calling any record
        // constructor. A changed, unsupported snapshot can project this one
        // batch through LTChars without replaying a show or an earlier batch.
        let mut colors = Vec::with_capacity(self.runs.len());
        for run in &self.runs {
            if !run.font.bind(py).is_exact_instance_of::<PyString>() {
                return Ok(None);
            }
            let state = run.state.bind(py);
            let stroke = glyphs::color(&state.getattr(intern!(py, "scolor"))?, &pattern)?;
            let fill = glyphs::color(&state.getattr(intern!(py, "ncolor"))?, &pattern)?;
            let (Some(stroke), Some(fill)) = (stroke, fill) else {
                return Ok(None);
            };
            colors.push((stroke, fill));
        }

        let out = PyList::empty(py);
        let mut id = format!("{}:c", page_id.to_str()?);
        let prefix_len = id.len();
        let mut start = 0;
        for (run, (stroke, fill)) in self.runs.iter().zip(colors) {
            let matrix = run.matrix.bind(py);
            let prefix: [f64; 4] = [
                matrix.get_item(0)?.extract()?,
                matrix.get_item(1)?.extract()?,
                matrix.get_item(2)?.extract()?,
                matrix.get_item(3)?.extract()?,
            ];
            let mut last_style: Option<(u64, Bound<PyAny>)> = None;
            for (offset, glyph) in self.glyphs[start..run.end].iter().enumerate() {
                let index = first_index + start + offset;
                let size_bits = glyph.height.to_bits();
                if last_style
                    .as_ref()
                    .is_none_or(|(size, _)| *size != size_bits)
                {
                    let value = style.call1((
                        run.font.bind(py),
                        glyph.height,
                        run.upright,
                        &stroke,
                        &fill,
                    ))?;
                    last_style = Some((size_bits, value));
                }
                let [a, b, c, d] = prefix;
                let bbox = bbox.call1(glyphs::project_bbox(geometry, glyph.bbox))?;
                id.truncate(prefix_len);
                write!(id, "{index:08}").expect("writing to String cannot fail");
                out.append(
                    fragment.call1((
                        id.as_str(),
                        page_id,
                        number,
                        index,
                        glyph.text.bind(py),
                        bbox,
                        &last_style
                            .as_ref()
                            .expect("style set for the current size")
                            .1,
                        (a, b, c, d, glyph.tx, glyph.ty),
                        glyph.advance,
                    ))?,
                )?;
            }
            start = run.end;
        }
        Ok(Some(out))
    }

    fn materialize<'py>(
        &self,
        py: Python<'py>,
        cls: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyList>> {
        let out = PyList::empty(py);
        let new_char = cls.getattr(intern!(py, "__new__"))?;
        let mut tags = self.tag_updates.iter().peekable();
        let mut start = 0;
        for run in &self.runs {
            let matrix = run.matrix.bind(py);
            let prefix = (
                matrix.get_item(0)?,
                matrix.get_item(1)?,
                matrix.get_item(2)?,
                matrix.get_item(3)?,
            );
            for (index, glyph) in (start..run.end).zip(&self.glyphs[start..run.end]) {
                let char = new_char.call1((cls,))?;
                char.setattr(intern!(py, "_text"), glyph.text.bind(py))?;
                char.setattr(
                    intern!(py, "matrix"),
                    (
                        &prefix.0, &prefix.1, &prefix.2, &prefix.3, glyph.tx, glyph.ty,
                    ),
                )?;
                char.setattr(intern!(py, "fontname"), run.font.bind(py))?;
                char.setattr(intern!(py, "ncs"), run.ncs.bind(py))?;
                char.setattr(intern!(py, "graphicstate"), run.state.bind(py))?;
                char.setattr(intern!(py, "adv"), glyph.advance)?;
                char.setattr(intern!(py, "upright"), run.upright)?;
                let (x0, y0, x1, y1) = glyph.bbox;
                char.setattr(intern!(py, "x0"), x0)?;
                char.setattr(intern!(py, "y0"), y0)?;
                char.setattr(intern!(py, "x1"), x1)?;
                char.setattr(intern!(py, "y1"), y1)?;
                char.setattr(intern!(py, "width"), glyph.width)?;
                char.setattr(intern!(py, "height"), glyph.height)?;
                char.setattr(intern!(py, "size"), glyph.height)?;
                char.setattr(intern!(py, "bbox"), glyph.bbox)?;
                let (mcid, tag) = if tags.peek().is_some_and(|tag| tag.glyph == index) {
                    let tag = tags.next().expect("peeked tag");
                    (&tag.mcid, &tag.name)
                } else {
                    (&run.mcid, &run.tag)
                };
                char.setattr(intern!(py, "mcid"), mcid.bind(py))?;
                char.setattr(intern!(py, "tag"), tag.bind(py))?;
                out.append(char)?;
            }
            start = run.end;
        }
        Ok(out)
    }

    fn __traverse__(&self, visit: PyVisit<'_>) -> Result<(), PyTraverseError> {
        for glyph in &self.glyphs {
            visit.call(&glyph.text)?;
        }
        for run in &self.runs {
            visit.call(&run.font)?;
            visit.call(&run.state)?;
            visit.call(&run.ncs)?;
            visit.call(&run.matrix)?;
            visit.call(&run.mcid)?;
            visit.call(&run.tag)?;
        }
        for tag in &self.tag_updates {
            visit.call(&tag.mcid)?;
            visit.call(&tag.name)?;
        }
        Ok(())
    }

    fn __clear__(&mut self) {
        self.glyphs.clear();
        self.runs.clear();
        self.tag_updates.clear();
    }
}
