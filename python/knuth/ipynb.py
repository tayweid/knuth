"""Jupyter notebooks as documents: .ipynb read as percent text, and written back.

The page edits one thing, percent-format text (percent.py). A notebook is
that text in another container, so it is translated at the file's edge and
nowhere else: `notebook_text` when a notebook is read, `document_to_notebook`
when it is written. Implemented once, here, in Python; the engine calls it
for a path (files.py), and a page with no engine path calls it through the
`convert` request (server.py) or its in-tab copy (pyodide-kernel.ts).

Reading (a notebook cell -> a percent cell):
- code -> program cell. A line that is not Python (a magic or shell escape,
  `%...` / `!...`, in a cell that does not parse as Python) is commented
  with the "#% " prefix, as is any line the percent parser would take for
  a cell marker or an output line. Writing strips the prefix again, so a
  notebook's `%matplotlib inline` is inert in Knuth and intact in Jupyter.
- markdown -> text cell with the canonical "# " prose prefix.
- raw -> a "# %% [raw]" program cell, every line commented.
- a first code cell holding a PEP 723 block (`# /// script`, where uv and
  juv keep a notebook's packages) -> the document's preamble.
- text outputs (streams, a result's text/plain, an error's name) -> the
  cell's "#->" output lines. An image or other display another editor
  left, which the page does not show, is a line saying so (KEPT_IMAGE):
  the cell's output lines then say everything its outputs hold, so
  running or clearing the cell here, which replaces the lines, replaces
  the image too.

Writing merges into the notebook already on disk rather than replacing it:
cells are matched to the ones they came from, and a matched cell keeps its
id, its metadata, and, while its output lines still say what its outputs
do, its outputs (images included) and execution count. A cell whose source
is unchanged keeps its source bytes too, so saving a notebook nobody
touched changes nothing in it. A cell Knuth ran since gets its output
lines as one stdout stream, and after it the figures those lines name
(`figs/<name>.svg`, the files every Knuth document's figures are) as SVG
images, when the writer can read them (`figures`). A scratch cell is a raw cell (Jupyter does not
run it either) that remembers its marker in `metadata.knuth.marker`, as
does any cell whose marker says more than its kind.
"""

from difflib import SequenceMatcher
from pathlib import Path
import ast
import json
import re
import uuid

from . import env
from .artifacts import figure_refs
from .percent import (
    MARKER,
    OUTPUT_PREFIX,
    Cell,
    Document,
    parse_document,
    scratch_code,
    serialize_document,
    set_output,
    set_scratch_code,
)

MAGIC_PREFIXES = ("%", "!")
# A line kept out of Python's sight in the document and restored on write.
ESCAPE = "#% "
MARKERS = {"code": "# %%", "markdown": "# %% [markdown]", "raw": "# %% [raw]"}
# What a new notebook cell is hidden with when it only lists packages (juv).
HIDDEN = {"jupyter": {"source_hidden": True}}
# Output lines are a receipt, not a log: the same bound `knuth run` keeps.
MAX_OUTPUT_LINES = 40
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
# The output line for a display the notebook holds and the page does not show.
KEPT_IMAGE = "(image kept in the notebook; run the cell to draw it here)"
KEPT_OUTPUT = "(output kept in the notebook; run the cell to see it here)"
# How a figure Knuth embedded is told from one another editor drew.
OURS = {"knuth": {"figure": True}}


def is_notebook(path):
    return str(path).lower().endswith(".ipynb")


# --- one cell, read ---------------------------------------------------------


def _source_lines(cell):
    source = cell.get("source", "")
    if isinstance(source, list):
        source = "".join(part for part in source if isinstance(part, str))
    if not isinstance(source, str):
        source = ""
    lines = source.splitlines()
    while lines and not lines[-1].strip():
        lines.pop()
    return lines


def _is_python(lines):
    try:
        ast.parse("\n".join(lines))
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    return True


def _needs_escape(line):
    return bool(MARKER.match(line)) or line.startswith(("#%", OUTPUT_PREFIX))


def _code_lines(lines):
    """(lines as the document holds them, how many were commented out)."""
    magics = not _is_python(lines)
    out, commented = [], 0
    for line in lines:
        if (magics and line.lstrip().startswith(MAGIC_PREFIXES)) or _needs_escape(line):
            out.append(ESCAPE + line)
            commented += 1
        else:
            out.append(line)
    return out, commented


def _uncode_lines(lines):
    return [line[len(ESCAPE):] if line.startswith(ESCAPE) else line for line in lines]


def _prose_lines(lines):
    out = []
    for line in lines:
        # "# %%…" would open a cell; a backslash reads the same in markdown.
        if line.startswith("%%"):
            line = "\\" + line
        out.append("# " + line if line else "#")
    return out


def _unprose_lines(lines):
    out = []
    for line in lines:
        if line == "#":
            out.append("")
        elif line.startswith("# "):
            out.append(line[2:])
        else:
            out.append(line[1:] if line.startswith("#") else line)
    return out


def _text(value):
    if isinstance(value, list):
        return "".join(part for part in value if isinstance(part, str))
    return value if isinstance(value, str) else ""


def _receipt(outputs, kept=True):
    """A code cell's outputs as the text of its output lines, or None.
    `kept` off leaves out the lines for displays the notebook keeps: for
    text that is leaving the notebook (knuth import, a rename to .py)."""
    parts = []
    for output in outputs if isinstance(outputs, list) else []:
        if not isinstance(output, dict):
            continue
        kind = output.get("output_type")
        if kind == "stream":
            parts.append(_text(output.get("text")))
        elif kind == "execute_result":
            data = output.get("data")
            parts.append(_text(data.get("text/plain")) if isinstance(data, dict) else "")
        elif kind == "error":
            parts.append(f"{_text(output.get('ename'))}: {_text(output.get('evalue'))}")
        elif kind == "display_data" and kept and output.get("metadata") != OURS:
            data = output.get("data") if isinstance(output.get("data"), dict) else {}
            parts.append(KEPT_IMAGE if any(str(mime).startswith("image/") for mime in data) else KEPT_OUTPUT)
    text = ""
    for part in parts:
        if text and part and not text.endswith("\n"):
            text += "\n"
        text += part
    return _trim(_ANSI.sub("", text))


def _figure_output(svg):
    return {
        "data": {"image/svg+xml": svg.splitlines(keepends=True), "text/plain": ["<Figure>"]},
        "metadata": {"knuth": {"figure": True}},
        "output_type": "display_data",
    }


def _drawn(outputs):
    """The SVG figures a cell's outputs are, in order: what Knuth wrote for
    a run. None when it shows anything else (a PNG, a table as HTML), which
    only another editor's run left there."""
    svgs = []
    for output in outputs if isinstance(outputs, list) else []:
        if not isinstance(output, dict) or output.get("output_type") not in {"display_data", "execute_result"}:
            continue
        data = output.get("data") if isinstance(output.get("data"), dict) else {}
        shown = set(data) - {"text/plain"}
        if output["output_type"] == "display_data" and shown == {"image/svg+xml"} and output.get("metadata") == OURS:
            svgs.append(_text(data["image/svg+xml"]))
        elif shown or output["output_type"] == "display_data":
            return None
    return svgs


def _trim(text):
    if text is None:
        return None
    lines = text.rstrip("\n").split("\n")
    if len(lines) > MAX_OUTPUT_LINES:
        lines = [*lines[:MAX_OUTPUT_LINES], f"… (+{len(lines) - MAX_OUTPUT_LINES} more lines)"]
    return "\n".join(lines) or None


def _knuth_marker(raw, kinds):
    """The marker a cell remembers, when it still says one of `kinds`."""
    metadata = raw.get("metadata")
    knuth = metadata.get("knuth") if isinstance(metadata, dict) else None
    marker = knuth.get("marker") if isinstance(knuth, dict) else None
    if not isinstance(marker, str) or "\n" in marker:
        return None
    match = MARKER.match(marker)
    if not match:
        return None
    rest = match.group(1).strip()
    kind = "text" if rest.startswith("[markdown]") else "scratch" if rest == "scratch" else (
        "raw" if rest.startswith("[raw]") else "program"
    )
    return marker if kind in kinds else None


def _read_cell(raw, kept=True):
    """One notebook cell as (percent Cell without separators, receipt text,
    lines commented out). Raises ValueError for an unknown cell."""
    if not isinstance(raw, dict):
        raise ValueError("malformed notebook cell")
    kind = raw.get("cell_type")
    lines = _source_lines(raw)
    if kind == "code":
        source, commented = _code_lines(lines)
        marker = _knuth_marker(raw, {"program"}) or MARKERS["code"]
        return Cell("program", marker, source), _receipt(raw.get("outputs"), kept), commented
    if kind == "markdown":
        marker = _knuth_marker(raw, {"text"}) or MARKERS["markdown"]
        return Cell("text", marker, _prose_lines(lines)), None, 0
    if kind == "raw":
        scratch = _knuth_marker(raw, {"scratch"})
        if scratch:
            cell = Cell("scratch", scratch)
            set_scratch_code(cell, "\n".join(lines))
            return cell, None, 0
        marker = _knuth_marker(raw, {"raw"}) or MARKERS["raw"]
        return Cell("program", marker, _prose_lines(lines)), None, len(lines)
    raise ValueError(f"unknown cell type {kind!r}")


def _is_header_cell(raw):
    """A first code cell that is the notebook's PEP 723 block."""
    if not isinstance(raw, dict) or raw.get("cell_type") != "code":
        return False
    lines = _source_lines(raw)
    return bool(lines) and lines[0] == env.HEADER_OPEN and env.find_header("\n".join(lines)) is not None


def _key(cell):
    """What makes two cells the same cell's text, blank edges aside."""
    lines = list(cell.source)
    while lines and not lines[-1].strip():
        lines.pop()
    return (cell.marker, tuple(lines))


# --- a notebook, read -------------------------------------------------------


def _load(text):
    try:
        data = json.loads(text)
    except ValueError:
        raise ValueError("not a notebook (invalid JSON)") from None
    if not isinstance(data, dict) or not isinstance(data.get("cells"), list):
        raise ValueError("not a notebook (no cells list)")
    if data.get("nbformat") != 4:
        raise ValueError(f"unsupported nbformat {data.get('nbformat')!r} (4 required)")
    return data


def notebook_to_document(text, kept=True):
    """Parse .ipynb JSON into a percent Document (`kept`: _receipt).

    Returns (document, commented) where commented counts the lines that
    had to be commented out. Raises ValueError for anything that is not
    an nbformat-4 notebook.
    """
    data = _load(text)
    doc = Document(trailing_newline=True)
    commented = 0
    cells = data["cells"]
    if cells and _is_header_cell(cells[0]):
        doc.preamble = [*_source_lines(cells[0]), ""]
        cells = cells[1:]
    receipts = []
    for raw in cells:
        cell, receipt, count = _read_cell(raw, kept)
        commented += count
        doc.cells.append(cell)
        receipts.append(receipt)
    if not doc.cells:
        # An empty notebook is one empty cell to type in.
        doc.cells.append(Cell("program", MARKERS["code"]))
        receipts.append(None)

    # Blank separator lines between cells, the percent-file convention,
    # below a cell's output lines when it has them.
    for cell in doc.cells[:-1]:
        cell.source.append("")
    for cell, receipt in zip(doc.cells, receipts):
        if receipt is not None:
            set_output(cell, receipt)
    return doc, commented


def notebook_text(text, kept=True):
    """A notebook as the document text the page edits."""
    return serialize_document(notebook_to_document(text, kept)[0])


# --- a notebook, written ----------------------------------------------------


def _output_text(cell):
    if not cell.output:
        return None
    lines = []
    for line in cell.output:
        rest = line[len(OUTPUT_PREFIX):]
        lines.append(rest[1:] if rest.startswith(" ") else rest)
    return "\n".join(lines).rstrip("\n") or None


def _write_cell(cell):
    """A percent cell as (notebook cell type, source lines, marker to
    remember or None)."""
    marker, lines = _key(cell)
    match = MARKER.match(marker)
    rest = match.group(1).strip() if match else ""
    if cell.kind == "text":
        kind, source = "markdown", _unprose_lines(lines)
    elif cell.kind == "scratch":
        scratch = Cell("scratch", marker, list(lines))
        kind, source = "raw", (scratch_code(scratch).split("\n") if lines else [])
    elif rest.startswith("[raw]"):
        kind, source = "raw", _unprose_lines(lines)
    else:
        kind, source = "code", _uncode_lines(lines)
    plain = marker == MARKERS[kind] and cell.kind != "scratch"
    return kind, source, None if plain else marker


def _source(lines, like=None):
    """Lines as a notebook stores them: one string per line, newline kept
    on all but the last (or one string, when the cell it replaces was)."""
    if isinstance(like, str):
        return "\n".join(lines)
    return [line + "\n" for line in lines[:-1]] + lines[-1:]


def _with_marker(metadata, marker):
    """Cell metadata remembering `marker`, or forgetting one (None)."""
    metadata = dict(metadata) if isinstance(metadata, dict) else {}
    knuth = dict(metadata["knuth"]) if isinstance(metadata.get("knuth"), dict) else {}
    if marker is None:
        knuth.pop("marker", None)
    else:
        knuth["marker"] = marker
    if knuth:
        metadata["knuth"] = knuth
    else:
        metadata.pop("knuth", None)
    return metadata


def _new_id(taken):
    while True:
        cell_id = uuid.uuid4().hex[:8]
        if cell_id not in taken:
            taken.add(cell_id)
            return cell_id


def _empty_notebook():
    return {
        "cells": [],
        "metadata": {
            "kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
            "language_info": {"name": "python"},
        },
        "nbformat": 4,
        "nbformat_minor": 5,
    }


def _pairs(old_keys, new_keys):
    """{new index: old index}: the cell each written cell came from. Equal
    cells pair; within a changed run, cells pair in order (an edited cell
    is still its cell)."""
    pairs = {}
    matcher = SequenceMatcher(None, old_keys, new_keys, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag in {"equal", "replace"}:
            for offset in range(min(i2 - i1, j2 - j1)):
                pairs[j1 + offset] = i1 + offset
    return pairs


def document_to_notebook(text, base=None, figures=None):
    """Document text as .ipynb JSON, merged into `base` (the notebook's
    current JSON) when that is a notebook; a new notebook otherwise.

    `figures` is the figure files beside the document that its output
    lines name and the writer could read: {"figs/<name>.svg": SVG text}.
    A cell whose figures are all there has outputs ending in exactly
    those; a cell that names none, or one that is missing (the folder not
    written yet, a figure from an earlier session), keeps whatever images
    its outputs had."""
    doc = parse_document(text)
    drawn = {}
    if isinstance(figures, dict):
        for cell in doc.cells:
            refs = figure_refs((_output_text(cell) or "").split("\n"))
            if refs and all(isinstance(figures.get(ref), str) for ref in refs):
                drawn[id(cell)] = [figures[ref] for ref in refs]
    try:
        data = _load(base) if isinstance(base, str) else None
    except ValueError:
        data = None
    fresh = data is None
    if fresh:
        data = _empty_notebook()
    old = [cell for cell in data["cells"] if isinstance(cell, dict)]
    minor = data.get("nbformat_minor")
    with_ids = isinstance(minor, int) and minor >= 5
    taken = {cell.get("id") for cell in old}

    # What is on disk, read the way the page read it.
    old_cells, old_receipts = [], []
    for index, raw in enumerate(old):
        if index == 0 and _is_header_cell(raw):
            cell, receipt = Cell("preamble", "", _source_lines(raw)), None
        else:
            try:
                cell, receipt, _ = _read_cell(raw)
            except ValueError:
                cell, receipt = Cell("unknown", repr(index)), None
        old_cells.append(cell)
        old_receipts.append(receipt)

    new_cells = list(doc.cells)
    preamble = list(doc.preamble)
    while preamble and not preamble[0].strip():
        preamble.pop(0)
    if any(line.strip() for line in preamble):
        new_cells.insert(0, Cell("preamble", "", preamble))

    pairs = _pairs([_key(c) for c in old_cells], [_key(c) for c in new_cells])
    written = []
    for index, cell in enumerate(new_cells):
        if cell.kind == "preamble":
            kind, source, marker = "code", list(_key(cell)[1]), None
        else:
            kind, source, marker = _write_cell(cell)
        before = pairs.get(index)
        raw = old[before] if before is not None else None
        if raw is not None and (raw.get("cell_type") != kind or (old_cells[before].kind == "preamble") != (cell.kind == "preamble")):
            raw = None
        if raw is None:
            out = {"cell_type": kind}
            if kind == "code":
                out["execution_count"] = None
            if with_ids:
                out["id"] = _new_id(taken)
            # A cell that only lists packages stays out of a reader's way.
            listing = cell.kind == "preamble" and env.find_header("\n".join(source)) is not None
            out["metadata"] = dict(HIDDEN) if listing else _with_marker({}, marker)
            if kind == "code":
                out["outputs"] = []
            out["source"] = _source(source)
            before_receipt = None
        else:
            out = dict(raw)
            if _key(old_cells[before]) != _key(cell):
                out["source"] = _source(source, raw.get("source"))
            metadata = raw.get("metadata") if isinstance(raw.get("metadata"), dict) else {}
            if cell.kind != "preamble" and _with_marker(metadata, marker) != metadata:
                out["metadata"] = _with_marker(metadata, marker)
            before_receipt = old_receipts[before]
        if kind == "code" and cell.kind != "preamble":
            receipt = _output_text(cell)
            svgs = drawn.get(id(cell))
            same = receipt == before_receipt and (
                svgs is None or (raw is not None and _drawn(raw.get("outputs")) == svgs)
            )
            if not same:
                out["execution_count"] = None
                out["outputs"] = [] if receipt is None else [{
                    "name": "stdout",
                    "output_type": "stream",
                    "text": [line + "\n" for line in receipt.split("\n")],
                }]
                out["outputs"] += [_figure_output(svg) for svg in svgs or []]
        written.append(out)
    data["cells"] = written

    # The file's own indentation and final newline, Jupyter's for a new one.
    indent = 1
    if not fresh:
        found = re.search(r"\n([ \t]+)\"", base)
        indent = found.group(1) if found else None
    out = json.dumps(data, indent=indent, ensure_ascii=False)
    return out + "\n" if fresh or base.endswith("\n") else out


# --- knuth import -----------------------------------------------------------


def import_files(files, echo=print):
    """Convert each notebook to a sibling .py; never overwrite anything.

    Returns 1 if any file failed or was skipped, 0 when all converted.
    """
    failed = False
    for name in files:
        path = Path(name)
        target = path.with_suffix(".py")
        if not path.exists():
            echo(f"knuth import: no such file: {name}")
            failed = True
            continue
        if target.exists():
            echo(f"knuth import: refusing to overwrite {target}")
            failed = True
            continue
        try:
            doc, commented = notebook_to_document(path.read_text(encoding="utf-8"), kept=False)
        except ValueError as error:
            echo(f"knuth import: {path.name}: {error}")
            failed = True
            continue
        # newline="" so the LF the serializer emits is what lands on disk,
        # on every platform (DESIGN.md: everything Knuth writes is LF).
        with target.open("w", encoding="utf-8", newline="") as stream:
            # A new document, so it gets its environment header too.
            stream.write(env.with_header(serialize_document(doc))[0])
        note = f", {commented} line(s) commented out" if commented else ""
        echo(f"{path.name} -> {target.name} ({len(doc.cells)} cells{note})")
    return 1 if failed else 0
