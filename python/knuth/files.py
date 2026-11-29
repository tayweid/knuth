"""Documents by path: what the engine does for a page that has a real path.

A page served by the engine and running in Knuth.app (or any browser given
a `?open=` path) never touches the file itself. It names an absolute path
over the origin-checked socket and the engine reads, writes, stats, and
renames on its behalf — as the same user, on the same machine, so a path
the page can name is one the user could already open in Python. That is
the boundary, and it is the same one running a cell has.

Every function here returns the body of the reply event (without `type`
and `id`): either the data, or `{"error": <user-safe sentence>}`.
"""

import os
from pathlib import Path

from . import env, workbook
from .artifacts import figure_refs
from .ipynb import document_to_notebook, is_notebook, notebook_text
from .limits import (
    MAX_DOCUMENT_BYTES,
    MAX_FIGURE_BYTES,
    MAX_NOTEBOOK_BYTES,
    MAX_PATH_CHARS,
    MAX_WORKBOOK_BYTES,
)
from .percent import OUTPUT_PREFIX
from .contract import atomic_write


def check_path(value):
    """An absolute path string, or the reason it is not."""
    if not isinstance(value, str) or not value:
        return None, "path must be a non-empty string"
    if len(value) > MAX_PATH_CHARS:
        return None, f"path exceeds {MAX_PATH_CHARS} characters"
    if "\0" in value:
        return None, "path contains a NUL byte"
    path = Path(value)
    if not path.is_absolute():
        return None, "path must be absolute"
    return path, None


def _modified(path):
    """Milliseconds since the epoch, the unit the page's poll already uses."""
    return int(path.stat().st_mtime * 1000)


def open_document(value, sheet=None):
    path, error = check_path(value)
    if error:
        return {"error": error}
    try:
        size = path.stat().st_size
    except FileNotFoundError:
        return {"error": f"{path.name} does not exist"}
    except OSError as exc:
        return {"error": f"{path.name} could not be read: {exc.strerror or exc}"}
    if not path.is_file():
        return {"error": f"{path.name} is not a file"}
    if workbook.is_workbook(path):
        # Read, never written: one sheet as CSV text under the workbook's
        # own path, for the page's read-only grid (workbook.py). `sheet`
        # names which; the reply lists the rest.
        if size > MAX_WORKBOOK_BYTES:
            return {"error": f"{path.name} is larger than {MAX_WORKBOOK_BYTES // (1024 * 1024)} MB"}
        try:
            text, book = workbook.read_sheet(path, sheet)
        except ValueError as exc:
            return {"error": str(exc)}
        return {
            "path": str(path),
            "name": path.name,
            "text": text,
            "modified": _modified(path),
            "workbook": book,
        }
    limit = MAX_NOTEBOOK_BYTES if is_notebook(path) else MAX_DOCUMENT_BYTES
    if size > limit:
        return {"error": f"{path.name} is larger than {limit // (1024 * 1024)} MB"}
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return {"error": f"{path.name} could not be read: {exc.strerror or exc}"}
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return {"error": f"{path.name} is not UTF-8 text"}

    if is_notebook(path):
        # A notebook is a document under its own path: the page gets its
        # cells as percent text, and save_document writes them back into
        # it (ipynb.py).
        try:
            text = notebook_text(text)
        except ValueError as exc:
            return {"error": f"{path.name} is {exc}"}
        if len(text.encode("utf-8")) > MAX_DOCUMENT_BYTES:
            return {"error": f"{path.name} has more than {MAX_DOCUMENT_BYTES // (1024 * 1024)} MB of cells"}
    return {
        "path": str(path),
        "name": path.name,
        "text": text,
        "modified": _modified(path),
    }


def save_document(value, text):
    path, error = check_path(value)
    if error:
        return {"error": error}
    if not isinstance(text, str):
        return {"error": "text must be a string"}
    if path.exists() and not path.is_file():
        return {"error": f"{path.name} is not a file"}
    if workbook.is_workbook(path):
        # Whatever the page holds, it is never written over a workbook.
        return {"error": f"{path.name} is an Excel workbook, which Knuth only reads"}
    header = None
    if is_notebook(path):
        # Written into the notebook that is there, which keeps what the
        # page never held: ids, metadata, and outputs nothing has redone.
        text = document_to_notebook(text, _read_text(path), _figures_beside(path, text))
    elif not path.exists() and path.suffix.lower() == ".py":
        # A new document gets its environment header (ENVIRONMENT.md). The
        # reply carries the lines so the page splices them into its copy.
        # Only a Python one: a CSV or a README saved as new stays as typed.
        text, header = env.with_header(text)
    try:
        atomic_write(path, text)
    except OSError as exc:
        return {"error": f"{path.name} could not be saved: {exc.strerror or exc}"}
    reply = {"path": str(path), "modified": _modified(path)}
    if header:
        reply["header"] = header
    return reply


def _figures_beside(path, text):
    """The figure files a document's output lines name, read from its
    folder: {"figs/<name>.svg": SVG text} for those that are there. A
    notebook holds its figures inside itself, so its save puts them in."""
    found = {}
    for line in text.split("\n"):
        if not line.startswith(OUTPUT_PREFIX):
            continue
        for ref in figure_refs([line[len(OUTPUT_PREFIX):]]):
            if ref not in found:
                svg = _read_text(path.parent / ref)
                if svg is not None and len(svg.encode("utf-8")) <= MAX_FIGURE_BYTES:
                    found[ref] = svg
    return found


def _read_text(path):
    """A file's text, or None when it is not there to read."""
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def document_text(value, kept=True):
    """The text the page holds for the document at a path: a notebook's
    cells as percent text, any other file's own. None when unreadable.
    `kept` off: without the lines for what only the notebook holds."""
    text = _read_text(Path(value))
    if text is None or not is_notebook(value):
        return text
    try:
        return notebook_text(text, kept)
    except ValueError:
        return None


def stat_document(value):
    path, error = check_path(value)
    if error:
        return {"error": error}
    try:
        if not path.is_file():
            return {"path": str(path), "modified": None}
        return {"path": str(path), "modified": _modified(path)}
    except OSError:
        return {"path": str(path), "modified": None}


def rename_document(value, name):
    """Rename within the file's own folder; a new name never moves it."""
    path, error = check_path(value)
    if error:
        return {"error": error}
    if not isinstance(name, str) or not name.strip():
        return {"error": "name must be a non-empty string"}
    name = name.strip()
    if name in {".", ".."} or "/" in name or "\\" in name or "\0" in name:
        return {"error": "name must be a file name, not a path"}
    if len(name.encode("utf-8")) > 255:
        return {"error": "name is too long"}
    target = path.with_name(name)
    if not path.is_file():
        return {"error": f"{path.name} does not exist"}
    if target.exists() and not os.path.samefile(path, target):
        return {"error": f"{name} already exists"}
    if is_notebook(path) != is_notebook(target):
        # A name that changes what the file is (a.ipynb to a.py, or back)
        # rewrites it as that, rather than leaving JSON under a .py name.
        text = document_text(path, kept=is_notebook(target))
        if text is None:
            return {"error": f"{path.name} could not be read"}
        saved = save_document(str(target), text)
        if "error" in saved:
            return saved
        path.unlink(missing_ok=True)
        return {"path": str(target), "name": target.name, "modified": _modified(target)}
    try:
        os.replace(path, target)
    except OSError as exc:
        return {"error": f"{path.name} could not be renamed: {exc.strerror or exc}"}
    return {"path": str(target), "name": target.name, "modified": _modified(target)}
