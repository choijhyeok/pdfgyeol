//! Resource registration and state operations for the private graphics interpreter.

use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFloat, PyInt, PyList, PyMapping, PyString, PyTuple};

use crate::{Argument, ContentDispatch, Instruction, Number, MAX_STREAM_BYTES};

#[derive(Clone, Copy)]
pub(crate) enum Op {
    Save,
    Restore,
    Concat,
    Font,
    Matrix,
    Move,
    Show,
}

pub(crate) const OP_COUNT: usize = 7;

#[derive(Default)]
pub(crate) struct Counts {
    pub(crate) executed: [usize; OP_COUNT],
    pub(crate) declined: [usize; OP_COUNT],
    pub(crate) runs: usize,
    pub(crate) longest: usize,
}

impl Op {
    fn name(self, py: Python<'_>) -> &Bound<'_, PyString> {
        match self {
            Self::Save => intern!(py, "do_q"),
            Self::Restore => intern!(py, "do_Q"),
            Self::Concat => intern!(py, "do_cm"),
            Self::Font => intern!(py, "do_Tf"),
            Self::Matrix => intern!(py, "do_Tm"),
            Self::Move => intern!(py, "do_Td"),
            Self::Show => intern!(py, "do_TJ"),
        }
    }
}

pub(crate) struct Bindings {
    // Only project-owned methods can be replaced by a Rust instruction.
    // The namespace view is live even when a device callback replaces a method.
    namespace: Py<PyMapping>,
    handlers: Py<PyDict>,
    upstream: Py<PyAny>,
}

impl Bindings {
    pub(crate) fn operation(
        &self,
        py: Python<'_>,
        word: &[u8],
        method: &Bound<'_, PyAny>,
    ) -> PyResult<Option<Op>> {
        let op = match word {
            b"q" => Op::Save,
            b"Q" => Op::Restore,
            b"cm" => Op::Concat,
            b"Tf" => Op::Font,
            b"Tm" => Op::Matrix,
            b"Td" => Op::Move,
            b"TJ" => Op::Show,
            _ => return Ok(None),
        };
        let allowed = self.handlers.bind(py).get_item(op.name(py))?;
        Ok(allowed.filter(|allowed| allowed.is(method)).map(|_| op))
    }

    fn owns_op(
        &self,
        py: Python<'_>,
        fields: &Bound<'_, PyDict>,
        op: Op,
        expected: &Bound<'_, PyAny>,
    ) -> PyResult<bool> {
        let name = op.name(py);
        if fields.contains(name)? {
            return Ok(false);
        }
        // An absent owned method should also use current Python dispatch.
        match self.namespace.bind(py).get_item(name) {
            Ok(live) => Ok(live.is(expected)),
            Err(error) if error.is_instance_of::<pyo3::exceptions::PyKeyError>(py) => Ok(false),
            Err(error) => Err(error),
        }
    }
}

#[pyfunction]
pub(crate) fn prepare_graphics_dispatch(
    py: Python<'_>,
    data: &[u8],
    factories: (Bound<'_, PyAny>, Bound<'_, PyAny>),
    interpreter: &Bound<'_, PyAny>,
    operators: &Bound<'_, PyDict>,
    bindings: (Bound<'_, PyMapping>, Bound<'_, PyDict>, Bound<'_, PyAny>),
) -> PyResult<Option<ContentDispatch>> {
    if data.len() > MAX_STREAM_BYTES {
        return Ok(None);
    }
    let (namespace, handlers, upstream) = bindings;
    crate::dispatch(
        py,
        data,
        &factories.0,
        &factories.1,
        interpreter,
        operators,
        Some(Bindings {
            namespace: namespace.unbind(),
            handlers: handlers.unbind(),
            upstream: upstream.unbind(),
        }),
    )
}

fn number(argument: &Argument) -> Option<f64> {
    match argument {
        Argument::Number(Number::Int(value)) => Some(*value as f64),
        Argument::Number(Number::Float(value)) => Some(*value),
        _ => None,
    }
}

fn numbers<const N: usize>(args: &[Argument]) -> Option<[f64; N]> {
    let mut values = [0.0; N];
    for (target, arg) in values.iter_mut().zip(args) {
        *target = number(arg)?;
    }
    Some(values)
}

fn matrix(value: &Bound<'_, PyAny>) -> PyResult<Option<[f64; 6]>> {
    let Ok(tuple) = value.cast_exact::<PyTuple>() else {
        return Ok(None);
    };
    if tuple.len() != 6 {
        return Ok(None);
    }
    let mut result = [0.0; 6];
    for (target, value) in result.iter_mut().zip(tuple.iter()) {
        if !value.is_exact_instance_of::<PyInt>() && !value.is_exact_instance_of::<PyFloat>() {
            return Ok(None);
        }
        let Ok(value) = value.extract::<f64>() else {
            return Ok(None);
        };
        *target = value;
    }
    Ok(Some(result))
}

fn tuple(values: [f64; 6], py: Python<'_>) -> PyResult<Bound<'_, PyTuple>> {
    PyTuple::new(py, values)
}

fn strict(py: Python<'_>, upstream: &Bound<'_, PyAny>) -> PyResult<bool> {
    upstream
        .getattr(intern!(py, "settings"))?
        .getattr(intern!(py, "STRICT"))?
        .is_truthy()
}

fn apply(
    py: Python<'_>,
    interp: &Bound<'_, PyAny>,
    upstream: &Bound<'_, PyAny>,
    op: Op,
    args: &[Argument],
) -> PyResult<bool> {
    match op {
        Op::Save | Op::Restore => {
            let stack = interp.getattr(intern!(py, "gstack"))?;
            let Ok(stack) = stack.cast_exact::<PyList>() else {
                return Ok(false);
            };
            if matches!(op, Op::Save) {
                stack.append(interp.call_method0(intern!(py, "get_current_state"))?)?;
            } else if !stack.is_empty() {
                let restore = interp.getattr(intern!(py, "set_current_state"))?;
                let stack = interp.getattr(intern!(py, "gstack"))?;
                restore.call1((stack.call_method0(intern!(py, "pop"))?,))?;
            }
        }
        Op::Concat => {
            let Some([a1, b1, c1, d1, e1, f1]) = numbers(args) else {
                return Ok(false);
            };
            let Some([a0, b0, c0, d0, e0, f0]) = matrix(&interp.getattr(intern!(py, "ctm"))?)?
            else {
                return Ok(false);
            };
            let next = tuple(
                [
                    a0 * a1 + c0 * b1,
                    b0 * a1 + d0 * b1,
                    a0 * c1 + c0 * d1,
                    b0 * c1 + d0 * d1,
                    a0 * e1 + c0 * f1 + e0,
                    b0 * e1 + d0 * f1 + f0,
                ],
                py,
            )?;
            interp.setattr(intern!(py, "ctm"), &next)?;
            let set_ctm = interp
                .getattr(intern!(py, "device"))?
                .getattr(intern!(py, "set_ctm"))?;
            set_ctm.call1((interp.getattr(intern!(py, "ctm"))?,))?;
        }
        Op::Font => {
            let Some(size) = number(&args[1]) else {
                return Ok(false);
            };
            let font = interp.getattr(intern!(py, "fontmap")).and_then(|fontmap| {
                let name =
                    upstream.call_method1(intern!(py, "literal_name"), (args[0].to_object(py),))?;
                fontmap.get_item(name)
            });
            let font = match font {
                Ok(font) => font,
                Err(error) if error.is_instance_of::<pyo3::exceptions::PyKeyError>(py) => {
                    if strict(py, upstream)? {
                        // Let the actual lookup error be the cause of the interpreter error.
                        let operand = args[0].to_object(py).repr()?;
                        let kind = upstream.getattr(intern!(py, "PDFInterpreterError"))?;
                        let exception = kind.call1((format!("Undefined Font id: {operand}"),))?;
                        let exception = PyErr::from_value(exception);
                        exception.set_cause(py, Some(error));
                        return Err(exception);
                    }
                    interp
                        .getattr(intern!(py, "rsrcmgr"))?
                        .call_method1(intern!(py, "get_font"), (py.None(), PyDict::new(py)))?
                }
                Err(error) => return Err(error),
            };
            interp
                .getattr(intern!(py, "textstate"))?
                .setattr(intern!(py, "font"), font)?;
            interp
                .getattr(intern!(py, "textstate"))?
                .setattr(intern!(py, "fontsize"), size)?;
        }
        Op::Matrix | Op::Move => {
            let next = if matches!(op, Op::Matrix) {
                let Some(next) = numbers(args) else {
                    return Ok(false);
                };
                tuple(next, py)?
            } else {
                let Some([tx, ty]) = numbers(args) else {
                    return Ok(false);
                };
                let text = interp.getattr(intern!(py, "textstate"))?;
                let old = text.getattr(intern!(py, "matrix"))?;
                let Some([a, b, c, d, e, f]) = matrix(&old)? else {
                    return Ok(false);
                };
                let old = old.cast::<PyTuple>()?;
                let x = (tx * a + ty * c + e).into_pyobject(py)?.into_any();
                let y = (tx * b + ty * d + f).into_pyobject(py)?.into_any();
                PyTuple::new(
                    py,
                    [
                        old.get_item(0)?,
                        old.get_item(1)?,
                        old.get_item(2)?,
                        old.get_item(3)?,
                        x,
                        y,
                    ],
                )?
            };
            interp
                .getattr(intern!(py, "textstate"))?
                .setattr(intern!(py, "matrix"), next)?;
            interp
                .getattr(intern!(py, "textstate"))?
                .setattr(intern!(py, "linematrix"), (0, 0))?;
        }
        Op::Show => {
            let Argument::Object(seq) = &args[0] else {
                return Ok(false);
            };
            if !seq.bind(py).is_exact_instance_of::<PyList>() {
                return Ok(false);
            }
            if interp
                .getattr(intern!(py, "textstate"))?
                .getattr(intern!(py, "font"))?
                .is_none()
            {
                if strict(py, upstream)? {
                    let kind = upstream.getattr(intern!(py, "PDFInterpreterError"))?;
                    return Err(PyErr::from_value(kind.call1(("No font specified!",))?));
                }
                return Ok(true);
            }
            let render = interp
                .getattr(intern!(py, "device"))?
                .getattr(intern!(py, "render_string"))?;
            let text = interp.getattr(intern!(py, "textstate"))?;
            let ncs = interp
                .getattr(intern!(py, "graphicstate"))?
                .getattr(intern!(py, "ncs"))?;
            let state = interp
                .getattr(intern!(py, "graphicstate"))?
                .call_method0(intern!(py, "copy"))?;
            render.call1((text, seq.bind(py), ncs, state))?;
        }
    }
    Ok(true)
}

pub(crate) fn run(
    py: Python<'_>,
    interp: &Bound<'_, PyAny>,
    scope: Bindings,
    instructions: impl Iterator<Item = Instruction>,
    operands: &[Argument],
    counts: &mut Counts,
) -> PyResult<()> {
    let mut cursor = 0;
    let mut consecutive = 0;
    let no_operands = PyTuple::new(py, [interp])?;
    for Instruction {
        method,
        arity,
        operation,
    } in instructions
    {
        let args = &operands[cursor..cursor + arity as usize];
        cursor += arity as usize;
        if let Some(op) = operation {
            let fields = interp
                .getattr(intern!(py, "__dict__"))?
                .cast_into::<PyDict>()?;
            if scope.owns_op(py, &fields, op, method.bind(py))?
                && apply(py, interp, scope.upstream.bind(py), op, args)?
            {
                counts.executed[op as usize] += 1;
                counts.runs += usize::from(consecutive == 0);
                consecutive += 1;
                counts.longest = counts.longest.max(consecutive);
                continue;
            } else {
                counts.declined[op as usize] += 1;
                let args = args.iter().map(|arg| arg.to_object(py));
                interp.call_method1(op.name(py), PyTuple::new(py, args)?)?;
            }
        } else if arity == 0 {
            method.bind(py).call1(&no_operands)?;
        } else {
            let args = (0..args.len() + 1).map(|index| {
                if index == 0 {
                    interp.clone()
                } else {
                    args[index - 1].to_object(py)
                }
            });
            method.bind(py).call1(PyTuple::new(py, args)?)?;
        }
        consecutive = 0;
    }
    Ok(())
}

#[pyfunction]
pub(crate) fn register_resources(
    py: Python<'_>,
    interp: &Bound<'_, PyAny>,
    resources: &Bound<'_, PyDict>,
    upstream: &Bound<'_, PyAny>,
    color_space: &Bound<'_, PyAny>,
) -> PyResult<(usize, usize)> {
    interp.setattr(intern!(py, "resources"), resources)?;
    interp.setattr(intern!(py, "fontmap"), PyDict::new(py))?;
    // The private slot creates a fresh empty dict on first access, including
    // access by a resource callback. Untouched Form scopes need no map.
    interp.setattr(intern!(py, "_xobjects"), py.None())?;
    let defaults = upstream.getattr(intern!(py, "PREDEFINED_COLORSPACE"))?;
    interp.setattr(
        intern!(py, "csmap"),
        defaults.call_method0(intern!(py, "copy"))?,
    )?;
    if resources.is_empty() {
        return Ok((0, 0));
    }

    let bindings = upstream.call_method1(intern!(py, "dict_value"), (resources,))?;
    let mut fonts = 0;
    let mut bulk_xobjects = 0;
    for entry in bindings.call_method0(intern!(py, "items"))?.try_iter()? {
        let (key, value): (Bound<PyAny>, Bound<PyAny>) = entry?.extract()?;
        if key.eq(intern!(py, "Font"))? {
            let map = upstream.call_method1(intern!(py, "dict_value"), (value,))?;
            for entry in map.call_method0(intern!(py, "items"))?.try_iter()? {
                let (name, spec): (Bound<PyAny>, Bound<PyAny>) = entry?.extract()?;
                let id = if spec.is_instance(&upstream.getattr(intern!(py, "PDFObjRef"))?)? {
                    spec.getattr(intern!(py, "objid"))?
                } else {
                    py.None().into_bound(py)
                };
                let resolved = upstream.call_method1(intern!(py, "dict_value"), (spec,))?;
                let font = interp
                    .getattr(intern!(py, "rsrcmgr"))?
                    .call_method1(intern!(py, "get_font"), (id, resolved))?;
                interp
                    .getattr(intern!(py, "fontmap"))?
                    .set_item(name, font)?;
                fonts += 1;
            }
        } else if key.eq(intern!(py, "ColorSpace"))? {
            let map = upstream.call_method1(intern!(py, "dict_value"), (value,))?;
            for entry in map.call_method0(intern!(py, "items"))?.try_iter()? {
                let (name, spec): (Bound<PyAny>, Bound<PyAny>) = entry?.extract()?;
                let spec = upstream.call_method1(intern!(py, "resolve1"), (spec,))?;
                let color = color_space.call1((spec,))?;
                if !color.is_none() {
                    interp
                        .getattr(intern!(py, "csmap"))?
                        .set_item(name, color)?;
                }
            }
        } else if key.eq(intern!(py, "ProcSet"))? {
            let manager = interp.getattr(intern!(py, "rsrcmgr"))?;
            let get_procset = manager.getattr(intern!(py, "get_procset"))?;
            get_procset.call1((upstream.call_method1(intern!(py, "list_value"), (value,))?,))?;
        } else if key.eq(intern!(py, "XObject"))? {
            let map = upstream.call_method1(intern!(py, "dict_value"), (value,))?;
            if let Ok(source) = map.cast_exact::<PyDict>() {
                if source.is_empty() {
                    continue;
                }
                if source
                    .iter()
                    .all(|(key, _)| key.is_exact_instance_of::<PyString>())
                {
                    let target = interp.getattr(intern!(py, "xobjmap"))?;
                    if let Ok(target) = target.cast_exact::<PyDict>() {
                        if target.is_empty() {
                            target.update(source.as_mapping())?;
                            bulk_xobjects += source.len();
                            continue;
                        }
                    }
                }
            }
            for entry in map.call_method0(intern!(py, "items"))?.try_iter()? {
                let (name, object): (Bound<PyAny>, Bound<PyAny>) = entry?.extract()?;
                interp
                    .getattr(intern!(py, "xobjmap"))?
                    .set_item(name, object)?;
            }
        }
    }
    Ok((fonts, bulk_xobjects))
}
