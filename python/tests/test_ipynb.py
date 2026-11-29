"""Notebooks as documents: .ipynb read as percent text and written back
into itself, and `knuth import`'s one-way .py beside it."""

import json

import pytest

from knuth.ipynb import KEPT_IMAGE, document_to_notebook, import_files, notebook_text, notebook_to_document
from knuth.percent import parse_document, serialize_document


def notebook(*cells, nbformat=4):
    return json.dumps({"nbformat": nbformat, "nbformat_minor": 5, "cells": list(cells)})


def code(*lines, outputs=()):
    return {
        "cell_type": "code",
        "execution_count": 3,
        "source": [line + "\n" for line in lines],
        "outputs": list(outputs),
    }


def markdown(*lines):
    return {"cell_type": "markdown", "source": [line + "\n" for line in lines]}


def test_notebook_becomes_percent_document():
    doc, commented = notebook_to_document(notebook(
        markdown("# Demo", "", "Prose *here*."),
        code("%matplotlib inline", "import math", "!pip install nothing", "x = 1"),
        {"cell_type": "raw", "source": "raw text\npasses through"},
        code("print(x)", outputs=[{"output_type": "stream", "text": ["1\n"]}]),
    ))
    text = serialize_document(doc)
    reparsed = parse_document(text)
    assert serialize_document(reparsed) == text, "import output must round-trip"
    assert [c.kind for c in reparsed.cells] == ["text", "program", "program", "program"]

    # Markdown gets the canonical prose prefix; blanks become bare '#'.
    assert reparsed.cells[0].source[:3] == ["# # Demo", "#", "# Prose *here*."]
    # Magic and shell lines are commented out; real code is untouched.
    assert reparsed.cells[1].source[:4] == [
        "#% %matplotlib inline",
        "import math",
        "#% !pip install nothing",
        "x = 1",
    ]
    assert commented == 4, commented  # two magic lines, two raw lines
    # Raw cells arrive fully commented, under their own marker.
    assert reparsed.cells[2].marker == "# %% [raw]"
    assert reparsed.cells[2].source[:2] == ["# raw text", "# passes through"]
    # What a cell printed is its output lines.
    assert reparsed.cells[3].output == ["#-> 1"]


def test_marker_lookalikes_cannot_split_cells():
    # A commented magic ('# %%time'), a literal '# %%' comment in code, and
    # markdown prose starting '%%' would all parse as cell markers if
    # emitted verbatim; the importer must keep one notebook cell one cell.
    doc, _ = notebook_to_document(notebook(
        code("%%time", "# %% not a marker", "y = 2"),
        markdown("%%sql is a magic"),
    ))
    reparsed = parse_document(serialize_document(doc))
    assert [c.kind for c in reparsed.cells] == ["program", "text"]
    assert len(reparsed.cells) == 2, [c.marker for c in reparsed.cells]


def test_source_as_single_string():
    doc, _ = notebook_to_document(notebook(code("x = 1")) .replace(
        json.dumps(["x = 1\n"]), json.dumps("x = 1\n")))
    assert parse_document(serialize_document(doc)).cells[0].source[0] == "x = 1"


@pytest.mark.parametrize(
    "text, message",
    [
        ("not json", "invalid JSON"),
        (json.dumps({"cells": {}}), "no cells list"),
        (notebook(nbformat=3), "unsupported nbformat 3"),
        (notebook({"cell_type": "widget", "source": []}), "unknown cell type"),
    ],
)
def test_things_that_are_not_notebooks_are_refused(text, message):
    with pytest.raises(ValueError, match=message):
        notebook_to_document(text)


def test_convert_request_rides_the_same_converter():
    """The app's convert request (server.py) answers with this converter."""
    from knuth.server import _convert_response

    msg = _convert_response({"id": 9, "text": notebook(code("%time 1", "y = 2"))})
    assert msg == {
        "type": "converted",
        "id": 9,
        "text": "# %%\n#% %time 1\ny = 2\n",
        "commented": 1,
    }

    back = _convert_response({"id": 11, "to": "notebook", "text": "# %%\n#% %time 1\ny = 3\n", "base": notebook(code("%time 1", "y = 2"))})
    assert back["type"] == "converted" and back["id"] == 11, back
    assert json.loads(back["text"])["cells"][0]["source"] == ["%time 1\n", "y = 3"]

    refusal = _convert_response({"id": 10, "text": "not json"})
    assert refusal["type"] == "converted" and refusal["id"] == 10, refusal
    assert "invalid JSON" in refusal["error"] and "text" not in refusal, refusal


def test_import_files_converts_and_never_overwrites(tmp_path):
    lines = []
    echo = lines.append
    nb = tmp_path / "analysis.ipynb"
    nb.write_text(notebook(code("x = 40 + 2")))

    assert import_files([nb], echo=echo) == 0
    target = tmp_path / "analysis.py"
    written = target.read_bytes()
    # A new document, so it carries an environment header (ENVIRONMENT.md).
    assert written.startswith(b"# /// script\n") and written.endswith(b"# ///\n\n# %%\nx = 40 + 2\n")
    assert "analysis.ipynb -> analysis.py (1 cells)" in lines[-1]

    # A second import must refuse to clobber the (possibly edited) .py.
    assert import_files([nb], echo=echo) == 1
    assert "refusing to overwrite" in lines[-1]
    assert target.read_bytes() == written

    # Missing and malformed files fail the run but do not stop the batch.
    bad = tmp_path / "broken.ipynb"
    bad.write_text("{}")
    nb2 = tmp_path / "second.ipynb"
    nb2.write_text(notebook(code("y = 1")))
    assert import_files([tmp_path / "ghost.ipynb", bad, nb2], echo=echo) == 1
    assert (tmp_path / "second.py").exists()


# --- written back -----------------------------------------------------------

PNG = {"output_type": "display_data", "data": {"image/png": "iVBORw0KGgo=", "text/plain": ["<Figure>"]}, "metadata": {}}


def jupyter(cells, minor=5):
    """A notebook exactly as Jupyter writes one."""
    nb = {
        "cells": cells,
        "metadata": {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"}},
        "nbformat": 4,
        "nbformat_minor": minor,
    }
    return json.dumps(nb, indent=1, ensure_ascii=False, sort_keys=True) + "\n"


def sample():
    return jupyter([
        {"cell_type": "markdown", "id": "aa", "metadata": {}, "source": ["# Título\n", "\n", "Prose."]},
        {"cell_type": "code", "execution_count": 1, "id": "bb", "metadata": {"tags": ["keep"]},
         "outputs": [], "source": ["%matplotlib inline\n", "import math"]},
        {"cell_type": "code", "execution_count": 2, "id": "cc", "metadata": {},
         "outputs": [{"name": "stdout", "output_type": "stream", "text": ["3\n"]}, PNG],
         "source": "x = 1 + 2\nprint(x)"},
        {"cell_type": "raw", "id": "dd", "metadata": {}, "source": ["raw text"]},
    ])


def test_a_notebook_nobody_touched_is_written_back_byte_for_byte():
    base = sample()
    assert document_to_notebook(notebook_text(base), base) == base
    # Other tools' shapes too: no final newline, two-space indent, no ids.
    other = json.dumps(json.loads(jupyter([{"cell_type": "code", "execution_count": None, "metadata": {},
                                            "outputs": [], "source": ["a = 1\n", "\n"]}], minor=4)), indent=2)
    assert document_to_notebook(notebook_text(other), other) == other


def test_an_edit_keeps_everything_the_page_never_held():
    base = sample()
    text = notebook_text(base)
    assert "#% %matplotlib inline\nimport math\n" in text
    assert f"print(x)\n#-> 3\n#-> {KEPT_IMAGE}\n" in text
    edited = text.replace("import math", "import math, sys").replace("# Prose.", "# Prose, edited.")
    edited += "\n# %%\ny = 2\n"
    cells = json.loads(document_to_notebook(edited, base))["cells"]
    before = json.loads(base)["cells"]

    assert [c["id"] for c in cells[:4]] == ["aa", "bb", "cc", "dd"]
    assert cells[0]["source"] == ["# Título\n", "\n", "Prose, edited."]
    # The magic is live again in the notebook, and the cell keeps its tags.
    assert cells[1]["source"] == ["%matplotlib inline\n", "import math, sys"]
    assert cells[1]["metadata"] == {"tags": ["keep"]}
    # An untouched cell is the very same cell: its image, its count, and
    # its source still the one string it was.
    assert cells[2] == before[2]
    assert cells[3] == before[3]
    # A new cell is a valid one, with an id of its own.
    assert cells[4]["cell_type"] == "code" and cells[4]["source"] == ["y = 2"]
    assert cells[4]["outputs"] == [] and cells[4]["execution_count"] is None
    assert cells[4]["id"] not in {"aa", "bb", "cc", "dd"} and cells[4]["metadata"] == {}


def test_a_cell_knuth_ran_carries_its_output_lines():
    base = sample()
    text = notebook_text(base).replace(f"#-> 3\n#-> {KEPT_IMAGE}", "#-> 4\n#-> figs/x.svg")
    cell = json.loads(document_to_notebook(text, base))["cells"][2]
    assert cell["outputs"] == [{"name": "stdout", "output_type": "stream", "text": ["4\n", "figs/x.svg\n"]}]
    assert cell["execution_count"] is None
    # Output lines cleared: the notebook's outputs go with them.
    cleared = notebook_text(base).replace(f"#-> 3\n#-> {KEPT_IMAGE}\n", "")
    assert json.loads(document_to_notebook(cleared, base))["cells"][2]["outputs"] == []


def test_deleting_and_moving_cells_keeps_the_rest_paired():
    base = sample()
    doc = parse_document(notebook_text(base))
    del doc.cells[1]
    cells = json.loads(document_to_notebook(serialize_document(doc), base))["cells"]
    assert [c["id"] for c in cells] == ["aa", "cc", "dd"]
    assert cells[1]["outputs"][1] == PNG


def test_a_document_becomes_a_new_notebook_and_reads_back_the_same():
    text = (
        "# /// script\n# requires-python = \">=3.13\"\n# dependencies = []\n# ///\n\n"
        "# %% [markdown]\n# Hello\n#\n# World\n\n"
        "# %% load\nx = 1\n#-> 1\n\n"
        "# %% scratch\n#| x + 1\n\n"
        "# %%\n#% !ls\ny = 2\n"
    )
    made = document_to_notebook(text)
    nb = json.loads(made)
    assert nb["nbformat"] == 4 and nb["nbformat_minor"] == 5
    assert [c["cell_type"] for c in nb["cells"]] == ["code", "markdown", "code", "raw", "code"]
    assert len({c["id"] for c in nb["cells"]}) == 5
    # The packages are a hidden first cell, where uv and juv keep them.
    assert nb["cells"][0]["source"][0] == "# /// script\n"
    assert nb["cells"][0]["metadata"] == {"jupyter": {"source_hidden": True}}
    assert nb["cells"][2]["metadata"] == {"knuth": {"marker": "# %% load"}}
    # A scratch cell is one Jupyter does not run either.
    assert nb["cells"][3]["source"] == ["x + 1"]
    assert nb["cells"][4]["source"] == ["!ls\n", "y = 2"]
    assert notebook_text(made) == text
    assert document_to_notebook(text, made) == made


def test_lines_that_only_look_like_magics_stay_python():
    nb = notebook(code("total = (a", "    % b)"))
    assert notebook_text(nb) == "# %%\ntotal = (a\n    % b)\n"


def test_a_broken_base_is_replaced_not_merged():
    made = json.loads(document_to_notebook("# %%\nx = 1\n", "{not json"))
    assert made["cells"][0]["source"] == ["x = 1"]


# --- figures ----------------------------------------------------------------

SVG = '<svg xmlns="http://www.w3.org/2000/svg">\n<path d="M0 0"/>\n</svg>\n'
REF = "figs/fig-0a1b2c3d.svg"


def test_a_cells_figure_files_are_its_outputs_and_stay_put():
    base = sample()
    # The third cell ran here: it printed 3 and its output names a figure.
    text = notebook_text(base).replace(f"#-> 3\n#-> {KEPT_IMAGE}", f"#-> 3\n#-> {REF}")
    made = document_to_notebook(text, base, {REF: SVG})
    assert notebook_text(made) == text  # its own figure is no "kept" line
    cells = json.loads(made)["cells"]
    assert cells[1] == json.loads(base)["cells"][1]  # names none: its PNG stays
    assert [o["output_type"] for o in cells[2]["outputs"]] == ["stream", "display_data"]
    assert "".join(cells[2]["outputs"][1]["data"]["image/svg+xml"]) == SVG
    # Saved again, nothing moves; nor when the file cannot be read (another
    # session, the folder not written yet): the notebook has the figure.
    assert document_to_notebook(text, made, {REF: SVG}) == made
    assert document_to_notebook(text, made, {}) == made
    assert document_to_notebook(text, made) == made
    # The drawing changed under the same output lines: the image follows.
    other = SVG.replace("M0 0", "M1 1")
    again = json.loads(document_to_notebook(text, made, {REF: other}))["cells"]
    assert "".join(again[2]["outputs"][1]["data"]["image/svg+xml"]) == other


def test_a_notebooks_save_reads_the_figures_beside_it(tmp_path):
    from knuth import files

    notebook_path = tmp_path / "nb.ipynb"
    notebook_path.write_text(sample())
    (tmp_path / "figs").mkdir()
    (tmp_path / "figs" / "fig-0a1b2c3d.svg").write_text(SVG)
    (tmp_path / "figs" / "growth.svg").write_text(SVG.replace("M0 0", "M2 2"))
    text = notebook_text(sample()).replace(f"#-> 3\n#-> {KEPT_IMAGE}", f"#-> 3\n#-> figs/growth.svg\n#-> {REF}\n#-> figs/../../etc.svg")
    assert "error" not in files.save_document(str(notebook_path), text)
    outputs = json.loads(notebook_path.read_text())["cells"][2]["outputs"]
    # Named first, then the unnamed one; a path that is not a figure's is
    # only a line of text.
    assert [o["output_type"] for o in outputs] == ["stream", "display_data", "display_data"]
    assert "M2 2" in "".join(outputs[1]["data"]["image/svg+xml"])
    assert "".join(outputs[2]["data"]["image/svg+xml"]) == SVG


def test_another_editors_image_is_a_line_and_goes_when_the_cell_is_run_or_cleared():
    base = jupyter([{"cell_type": "code", "execution_count": 1, "id": "p1", "metadata": {},
                     "outputs": [PNG], "source": ["plot()"]}])
    text = notebook_text(base)
    assert text == f"# %%\nplot()\n#-> {KEPT_IMAGE}\n"
    assert document_to_notebook(text, base) == base  # left alone, it stays
    # Run here and nothing printed or drawn, or its outputs cleared: the
    # line is gone, and the image with it.
    assert json.loads(document_to_notebook("# %%\nplot()\n", base))["cells"][0]["outputs"] == []
    # Run here and drawn: Knuth's figure takes its place.
    ran = json.loads(document_to_notebook(f"# %%\nplot()\n#-> {REF}\n", base, {REF: SVG}))["cells"][0]
    assert [o["output_type"] for o in ran["outputs"]] == ["stream", "display_data"]
    assert "image/png" not in ran["outputs"][1]["data"]
