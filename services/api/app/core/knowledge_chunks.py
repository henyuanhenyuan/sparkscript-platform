"""Bounded knowledge passages that retain their original production context."""

import re
from dataclasses import dataclass, field


CHUNK_LIMIT = 600
_PARAGRAPH_END = re.compile(r"\r?\n[ \t]*\r?\n+")
_SENTENCE_END = re.compile(r"[。！？!?]+[”’」』）)]*|\.(?=\s)")
_LINE_END = re.compile(r"\r?\n|[；;]")
_SECTION_LABELS = {"opening": "开头", "closing": "结尾",
                   **{f"point-{i}": f"卖点{i}" for i in range(1, 10)}}


@dataclass(frozen=True, slots=True)
class Block:
    content: str
    metadata: dict = field(default_factory=dict)


def split_text(value: str) -> list[str]:
    """Keep paragraphs first, then sentences, with a hard size limit."""
    value = value.strip()
    blocks = []
    start = 0
    while len(value) - start > CHUNK_LIMIT:
        window = value[start:start + CHUNK_LIMIT]
        fallback = 0
        for separator in (_PARAGRAPH_END, _SENTENCE_END, _LINE_END):
            boundary = max((match.end() for match in separator.finditer(window)), default=0)
            if boundary >= CHUNK_LIMIT // 2:
                end = boundary
                break
            fallback = max(fallback, boundary)
        else:
            end = fallback or CHUNK_LIMIT
        blocks.append(window[:end])
        start += end
    if start < len(value):
        blocks.append(value[start:])
    return blocks


def _string(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _section(part: dict, previous: str) -> str:
    for key in ("sectionId", "benchmarkBoundary"):
        if value := _string(part.get(key)):
            return value
    if (segment_id := _string(part.get("id"))) in _SECTION_LABELS:
        return segment_id
    label = _string(part.get("label"))
    if label in ("开头", "开场"):
        return "opening"
    if label in ("结尾", "收尾"):
        return "closing"
    if point := re.fullmatch(r"(?:塑品)?卖点\s*([1-9一二三四五六七八九])", label):
        number = point[1].translate(str.maketrans("一二三四五六七八九", "123456789"))
        return f"point-{number}"
    # Legacy visual-only rows without their own section follow the preceding shot.
    if label in ("", "画面", "分镜", "镜头") and not _string(part.get("speech")):
        return previous or "script"
    return label or previous or "script"


def _script_block(section: str, rows: list[tuple[str, dict]]) -> Block:
    labels = {"script": "分镜", **_SECTION_LABELS}
    metadata = {
        "sectionId": section,
        "sectionLabel": labels.get(section, section),
        "segmentIds": list(dict.fromkeys(part["id"] for _, part in rows if _string(part.get("id")))),
        "sourceParagraphs": list(dict.fromkeys(part["sourceParagraph"] for _, part in rows
                                               if type(part.get("sourceParagraph")) is int)),
        "referenceImages": list(dict.fromkeys(image for _, part in rows
                                              if isinstance(part.get("referenceImages"), list)
                                              for image in part["referenceImages"] if _string(image))),
    }
    templates = {part["standardScriptId"] for _, part in rows if _string(part.get("standardScriptId"))}
    if len(templates) == 1:
        metadata["standardScriptId"] = templates.pop()
    return Block("\n".join(line for line, _ in rows), metadata)


def script_blocks(segments: list[dict]) -> list[Block]:
    blocks = []
    batch: list[tuple[str, dict]] = []
    section = ""
    size = 0
    for part in segments:
        if not isinstance(part, dict):
            continue
        next_section = _section(part, section)
        speech, visual = (_string(part.get(key)) for key in ("speech", "visual"))
        fields = []
        if mode := _string(part.get("mode")):
            fields.append(f"拍法：{mode}")
        if speech:
            fields.append(f"口播：{speech}")
        if visual:
            fields.append(f"画面：{visual}")
        if not fields and part.get("referenceImages"):
            fields.append("原稿参考画面")
        for piece in split_text("\n".join(fields)):
            if batch and (section != next_section or size + 1 + len(piece) > CHUNK_LIMIT):
                blocks.append(_script_block(section, batch))
                batch, size = [], 0
            size += len(piece) + bool(batch)
            batch.append((piece, part))
            section = next_section
    if batch:
        blocks.append(_script_block(section, batch))
    return blocks


def _matching_slices(video: dict, transcript: str) -> list[dict]:
    speech = video.get("speech")
    if not isinstance(speech, dict) or speech.get("status") != "ready":
        return []
    if speech.get("assetId") is not None:
        from app.core.research.evidence import video_key

        url = _string(video.get("url") or video.get("sourceUrl"))
        try:
            if not url or speech["assetId"] != video_key(url):
                return []
        except ValueError:
            return []
    slices = speech.get("slices")
    if not isinstance(slices, list) or not slices:
        return []
    previous_start = previous_end = -1
    for part in slices:
        if not isinstance(part, dict) or not _string(part.get("text")):
            return []
        index, start, end = (part.get(key) for key in ("index", "startMs", "endMs"))
        if (any(type(value) is not int for value in (index, start, end)) or index < 0 or start < 0
                or end < start or start < previous_start or end < previous_end):
            return []
        previous_start, previous_end = start, end
    return slices if "\n".join(part["text"] for part in slices).strip() == transcript else []


def _spoken_block(rows: list[tuple[str, dict]]) -> Block:
    return Block("\n".join(line for line, _ in rows), {
        "startMs": rows[0][1]["startMs"], "endMs": rows[-1][1]["endMs"],
        "sliceIndices": list(dict.fromkeys(part["index"] for _, part in rows)),
    })


def transcript_blocks(video: dict) -> list[Block]:
    transcript = _string(video.get("transcript"))
    slices = _matching_slices(video, transcript)
    if not slices:
        return [Block(piece) for piece in split_text(transcript)]

    blocks = []
    batch: list[tuple[str, dict]] = []
    size = 0
    for part in slices:
        pieces = split_text(part["text"])
        if len(pieces) > 1:
            if batch:
                blocks.append(_spoken_block(batch))
                batch, size = [], 0
            # There is no alignment for the smaller pieces inside this slice.
            bounds = {"startMs": part["startMs"], "endMs": part["endMs"]}
            blocks.extend(Block(piece, {"sourceTimeRange": bounds, "sliceIndices": [part["index"]]}) for piece in pieces)
            continue
        piece = pieces[0]
        if batch and (size + 1 + len(piece) > CHUNK_LIMIT
                      or part["startMs"] - batch[-1][1]["endMs"] > 1500
                      or part["endMs"] - batch[0][1]["startMs"] > 45_000):
            blocks.append(_spoken_block(batch))
            batch, size = [], 0
        size += len(piece) + bool(batch)
        batch.append((piece, part))
    if batch:
        blocks.append(_spoken_block(batch))
    return blocks