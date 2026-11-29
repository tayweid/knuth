"""Safe names and ownership metadata for generated project artifacts."""

import hashlib
import json
import re
import unicodedata


MANIFEST_NAME = ".knuth-artifacts.json"
MANIFEST_VERSION = 1
MAX_FIGURE_NAME_BYTES = 128
WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def is_safe_figure_name(name):
    """Whether a Python binding is one portable SVG filename component."""
    return bool(
        isinstance(name, str)
        and name
        and not name.startswith("_")
        and name.isidentifier()
        and name == unicodedata.normalize("NFC", name)
        and len(name.encode("utf-8")) <= MAX_FIGURE_NAME_BYTES
        and name.upper() not in WINDOWS_RESERVED_NAMES
    )


# A figure no variable holds is named for its drawing (DESIGN.md): "fig-"
# and the first eight hex digits of its SVG's SHA-256. The same drawing is
# the same bytes (session.py, _figure_svg), so the same name; and no
# variable can be spelled with a hyphen, so it never meets a named one.
_UNNAMED = re.compile(r"fig-[0-9a-f]{8}")
FIGURE_REF = re.compile(r"figs/([^/\\]+)\.svg")


def unnamed_figure_name(svg):
    return "fig-" + hashlib.sha256(svg.encode("utf-8")).hexdigest()[:8]


def is_unnamed_figure_name(name):
    return isinstance(name, str) and _UNNAMED.fullmatch(name) is not None


def is_figure_name(name):
    """Whether figs/<name>.svg is a file Knuth writes: a figure a variable
    names, or an unnamed one's."""
    return is_unnamed_figure_name(name) or is_safe_figure_name(name)


def figure_refs(lines):
    """The figs/<name>.svg paths among a cell's output text lines, in order."""
    refs = []
    for line in lines:
        match = FIGURE_REF.fullmatch(line.strip())
        if match and is_figure_name(match.group(1)):
            refs.append(line.strip())
    return refs


def figure_path(name):
    if not is_figure_name(name):
        raise ValueError(f"unsafe figure artifact name: {name!r}")
    return f"figs/{name}.svg"


def manifest_text(names):
    paths = sorted(figure_path(name) for name in names)
    return json.dumps(
        {"version": MANIFEST_VERSION, "figures": paths},
        indent=2,
        ensure_ascii=False,
    ) + "\n"


def owned_figure_names(raw):
    """Parse only safe current-format paths; malformed manifests own nothing."""
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return set()
    if not isinstance(data, dict) or data.get("version") != MANIFEST_VERSION:
        return set()
    paths = data.get("figures")
    if not isinstance(paths, list):
        return set()
    names = set()
    for path in paths:
        if not isinstance(path, str) or not path.startswith("figs/") or not path.endswith(".svg"):
            return set()
        name = path[len("figs/") : -len(".svg")]
        if not is_figure_name(name) or figure_path(name) != path:
            return set()
        names.add(name)
    return names
