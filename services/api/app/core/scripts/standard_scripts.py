"""Read-only library of the production team's ten standard scripts."""

import json
from functools import lru_cache
from pathlib import Path

from app.core.errors import ApiError
from app.core.scripts.shooting_examples import get_example

ROOT = Path(__file__).resolve().parents[2] / "standard_scripts"

# Word paragraph numbers where the supplied scripts turn to the next selling point.
MIDDLE_TRANSITIONS = {
    "blush-countdown": (15, 24), "blush-side-by-side": (48, 56),
    "dual-two-ends": (15, 22), "dual-face-map": (48, 57),
    "highlight-pair": (14, 21), "highlight-finish": (44, 48),
    "mask-trial": (20, 31), "mask-unpack": (55, 64),
    "eye-mask-areas": (17, 27), "eye-mask-routine": (48, 54),
}


@lru_cache(maxsize=1)
def _catalog():
    scripts = json.loads((ROOT / "catalog.json").read_text(encoding="utf-8"))
    guides = json.loads((ROOT / "shooting-guide.json").read_text(encoding="utf-8"))
    return {script["id"]: {**script,"shootingGuide":guides[script["id"]]} for script in scripts}


def get_standard_script(key: str | None):
    return _catalog().get(key)


def standard_script_records():
    return _catalog().values()


def production_rows(standard):
    rows = [(i, row) for i, row in enumerate(standard["lines"], 1) if row["kind"] in {"speech", "direction", "image"}]
    voiced = [i for i, row in rows if row["kind"] == "speech"]
    if len(voiced) < 2:
        raise ApiError(409, "标准成稿缺少可对应的首尾口播行。")
    return rows, {voiced[0]: "opening", voiced[-1]: "closing"}


def five_sections(standard):
    rows, bounds = production_rows(standard)
    second, third = MIDDLE_TRANSITIONS[standard["id"]]
    first_middle = next(line for line, row in rows if row["kind"] == "speech" and line not in bounds)
    closing = next(i for i, role in bounds.items() if role == "closing")
    return {line: ("opening" if line < first_middle else "closing" if line >= closing
                   else "point-3" if row["paragraph"] >= third else "point-2" if row["paragraph"] >= second
                   else "point-1") for line, row in rows}


@lru_cache(maxsize=len(MIDDLE_TRANSITIONS))
def _section_locations(standard_id: str):
    standard = get_standard_script(standard_id)
    if standard is None:
        return {}
    rows, _ = production_rows(standard)
    sections = five_sections(standard)
    return {line: (row["paragraph"], sections[line]) for line, row in rows}


def section_for_saved_row(standard_id, source_line, source_paragraph):
    if not isinstance(standard_id, str) or standard_id not in MIDDLE_TRANSITIONS:
        return None
    locations = _section_locations(standard_id)
    if type(source_line) is int:
        match = locations.get(source_line)
        if match and (source_paragraph is None or match[0] == source_paragraph):
            return match[1]
        return None
    if type(source_paragraph) is int:
        sections = {section for paragraph, section in locations.values() if paragraph == source_paragraph}
        if len(sections) == 1:
            return sections.pop()
    return None


def get_standard_template(key: str):
    script = get_standard_script(key)
    if script:
        path = ROOT / "templates" / (script["id"] + ".csv")
        if path.is_file():
            return path, script["title"] + " · 可编辑套写模板.csv"
    return None


def list_standard_scripts():
    summaries = []
    for script in standard_script_records():
        summary = {field: value for field, value in script.items() if field != "lines"}
        guide = get_example(script["id"])
        if guide:
            summary.update({field: guide[field] for field in ("category", "opening", "beats", "closing")})
        summary["lineCount"] = sum(line["kind"] == "speech" for line in script["lines"])
        summary["imageCount"] = sum(len(line["images"]) for line in script["lines"])
        summaries.append(summary)
    return summaries


def get_standard_frame(key: str, filename: str):
    script = get_standard_script(key)
    if not script or Path(filename).name != filename:
        return None
    if any(filename in line["images"] for line in script["lines"]):
        return ROOT / "frames" / filename
    return None