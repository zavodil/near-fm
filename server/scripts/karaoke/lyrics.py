"""Pure helpers for karaoke: clean song lyrics into singable lines, and map the
word timings the aligner returns back onto those lines' words.

No third-party imports, so the unit tests run anywhere (python3 -m unittest).
"""

import re
from dataclasses import dataclass

# "[Chorus]", "[Verse 1]" (whole line or at the start of a line) name a section.
TAG_RE = re.compile(r"\[([^\]]*)\]")
# "(Beat drops hard, 808s rolling)" is a stage direction, "(oh yeah)" is sung.
PAREN_RE = re.compile(r"\(([^()]*)\)")
DIRECTION_RE = re.compile(
    r"\b(beat|beats|drops?|808s?|bpm|instrumental|intro|outro|verse|chorus|"
    r"pre-chorus|bridge|hook|fades?|fade-out|solo|interlude|spoken|music|"
    r"guitar|drums?|bass|synths?|piano|energy|tempo|vibe|vibes|sfx)\b",
    re.IGNORECASE,
)


@dataclass
class Line:
    text: str
    section: str | None
    words: list[str]


def _strip_directions(text: str) -> str:
    return PAREN_RE.sub(lambda m: "" if DIRECTION_RE.search(m.group(1)) else m.group(0), text)


def parse_lyrics(raw: str) -> list[Line]:
    """Singable lines, in order, each with its section and its words (split on spaces)."""
    lines: list[Line] = []
    section: str | None = None
    for raw_line in (raw or "").replace("\r\n", "\n").split("\n"):
        stripped = raw_line.strip()
        lead = TAG_RE.match(stripped)
        if lead:
            section = lead.group(1).strip() or None
        text = TAG_RE.sub("", stripped)
        text = _strip_directions(text)
        text = re.sub(r"[*_#`]", "", text)
        text = re.sub(r"\s+", " ", text).strip()
        if not re.search(r"\w", text):
            continue
        lines.append(Line(text=text, section=section, words=text.split(" ")))
    return lines


def alignment_text(lines: list[Line]) -> str:
    """The text handed to the aligner: one lyric line per text line."""
    return "\n".join(line.text for line in lines)


def _norm(s: str) -> str:
    """Letters and digits only, lowercased: what both sides agree on, whatever each
    does with spaces and punctuation."""
    return "".join(c for c in s.lower() if c.isalnum())


def map_timings(lines: list[Line], aligned: list[tuple[str, float, float]]):
    """Timings for every word of every line, from the aligner's (word, start, end) list.

    The aligner may split or merge words differently from our space-split words, so
    both sides are flattened to streams of letters/digits and matched by position
    (scaled, if the streams' lengths differ). A word's start/end is interpolated
    inside the aligned word its first/last character falls in.

    Returns a list (per line) of lists (per word) of (start, end), or None when
    nothing could be aligned.
    """
    # Aligned stream: for each character, (aligned word index, offset in word, word length).
    achars: list[tuple[int, int, int]] = []
    for i, (word, _, _) in enumerate(aligned):
        n = _norm(word)
        for o in range(len(n)):
            achars.append((i, o, len(n)))
    tokens = [_norm(w) for line in lines for w in line.words]
    total = sum(len(t) for t in tokens)
    if not achars or total == 0:
        return None

    def at(k: int, end: bool) -> float:
        j = min(len(achars) - 1, k * len(achars) // total)
        i, o, n = achars[j]
        _, s, e = aligned[i]
        frac = (o + 1) / n if end else o / n
        return s + (e - s) * frac

    flat: list[tuple[float, float] | None] = []
    k = 0
    for t in tokens:
        if not t:
            flat.append(None)  # "&", "—": no letters, takes its neighbour's time below
            continue
        flat.append((at(k, False), at(k + len(t) - 1, True)))
        k += len(t)

    # Fill letterless words; words never overlap or go back in time.
    out_flat: list[tuple[float, float]] = []
    prev_end = 0.0
    for item in flat:
        if item is None:
            item = (prev_end, prev_end)
        start = max(item[0], prev_end)
        end = max(item[1], start)
        out_flat.append((start, end))
        prev_end = end

    result, idx = [], 0
    for line in lines:
        result.append(out_flat[idx: idx + len(line.words)])
        idx += len(line.words)
    return result


def build_doc(lines: list[Line], timings, meta: dict) -> dict:
    """The karaoke.json document."""
    out_lines = []
    for line, times in zip(lines, timings):
        words = [
            {"text": w, "start": round(s, 3), "end": round(e, 3)}
            for w, (s, e) in zip(line.words, times)
        ]
        out_lines.append({
            "text": line.text,
            "section": line.section,
            "start": words[0]["start"],
            "end": words[-1]["end"],
            "words": words,
        })
    return {"version": 1, **meta, "lines": out_lines}
