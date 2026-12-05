"""Pure helpers for karaoke: clean song lyrics into singable lines, and map the
word timings the aligner returns back onto those lines' words.

No third-party imports, so the unit tests run anywhere (python3 -m unittest).
"""

import re
from dataclasses import dataclass
from difflib import SequenceMatcher

# "[Chorus]", "[Verse 1]" (whole line or at the start of a line) name a section.
TAG_RE = re.compile(r"\[([^\]]*)\]")
# "(Beat drops hard, 808s rolling)" is a stage direction, "(oh yeah)" is sung.
PAREN_RE = re.compile(r"\(([^()]*)\)")
DIRECTION_RE = re.compile(
    r"\b(beat|beats|drops?|808s?|bpm|instrumental|intro|outro|verses?|chorus|"
    r"pre-chorus|bridge|hook|fades?|fade-out|solo|interlude|spoken|music|"
    r"guitar|drums?|bass|synths?|piano|energy|tempo|vibe|vibes|sfx|"
    r"crowd|chant|chanting|choir|vocals?|harmony|harmonies|ad-?libs?|style|"
    r"hybrid|version|remix|a cappella|acapella)\b|×",
    re.IGNORECASE,
)
# "HIM: just made a swap" names who sings. A fixed list, so sung lines such as
# "TVL: a hundred million" stay as they are.
SPEAKER_RE = re.compile(
    r"^(?:him|her|both|all|choir|crowd|male|female|man|woman|girl|boy|duet|lead|"
    r"backing|backup|rapper|singer|vocalist)(?:\s*\d+)?\s*:\s+",
    re.IGNORECASE,
)
# Markdown around a whole line: "**Title**", "# Title", "*(...)*".
MD_WRAP_RE = re.compile(r"^[#>*_\s]+|[*_\s]+$")
# A section name heading a line that holds a whole verse (lyrics pasted without line
# breaks): "Chorus NVIDIA tokenized, ...", "Verse 1 Woke up, ...". Only on long lines,
# and only capitalised and followed by a capitalised word.
INLINE_SECTION_RE = re.compile(
    r"^(?:Final |Pre-?)?(?:Intro|Outro|Chorus|Verse|Bridge|Hook|Refrain)(?: \d+)?\s+(?=[A-Z0-9])"
)
LONG_LINE_WORDS = 14


@dataclass
class Line:
    text: str
    section: str | None
    words: list[str]
    stanza: int = 0  # blank lines and section tags start a new one


def _strip_directions(text: str) -> str:
    return PAREN_RE.sub(lambda m: "" if DIRECTION_RE.search(m.group(1)) else m.group(0), text)


def parse_lyrics(raw: str, title: str | None = None) -> list[Line]:
    """Singable lines, in order, each with its section and its words (split on spaces).

    Drops what is clearly not sung (section tags, stage directions in parentheses,
    singer labels, the song's title as a formatted heading) and nothing that might be.
    """
    lines: list[Line] = []
    section: str | None = None
    stanza, broke = 0, False
    for raw_line in (raw or "").replace("\r\n", "\n").split("\n"):
        stripped = raw_line.strip()
        unwrapped = MD_WRAP_RE.sub("", stripped)
        formatted = unwrapped != stripped
        lead = TAG_RE.match(unwrapped)
        if lead:
            section = lead.group(1).strip() or None
        if lead or not stripped:
            broke = True
        text = TAG_RE.sub("", unwrapped)
        text = _strip_directions(text)
        text = re.sub(r"[*_#`]", "", text)
        text = re.sub(r"\s+", " ", text).strip()
        text = SPEAKER_RE.sub("", text)
        if len(text.split(" ")) >= LONG_LINE_WORDS:
            text = INLINE_SECTION_RE.sub("", text)
        if not re.search(r"\w", text):
            continue
        # The title as a heading above the lyrics ("**Nearly December**").
        if not lines and formatted and title and _norm(text) == _norm(title):
            continue
        if broke and lines:
            stanza += 1
        broke = False
        lines.append(Line(text=text, section=section, words=text.split(" "), stanza=stanza))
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


# Scores of the sung-order search, in characters of normalized text.
UNHEARD_LINE = 2.0      # a lyric line the transcript has no match for
STRAY_CHAR = 0.25       # per transcript character matched to no line (ad-libs, mishearings)
REPEAT = 12.0           # each jump back to an earlier line (a block sung again)
MIN_REPEAT_MATCH = 0.8  # the first line sung again must match what was heard this well


def _line_score(line: str, heard: str) -> tuple[float, float]:
    """(score, ratio) of a lyric line against a span of the transcript: positive when
    they are more alike than not."""
    ratio = SequenceMatcher(None, line, heard, autojunk=False).ratio()
    return (ratio - 0.5) * (len(line) + len(heard)), ratio


def sung_order(lines: list[Line], heard: list[str]) -> tuple[list[int], dict]:
    """The order the lyric lines are actually sung in, from a transcript of the vocals.

    Songs often sing a block more times than the lyrics write it (a chorus twice in a
    row). Aligning the written lyrics to such a song makes every line after the repeat
    late. A segmental dynamic program matches lines to spans of the transcript's words:
    moving on to a later line is free (lines in between count as unheard), going back to
    an earlier one costs REPEAT. Only those repeats are added; every written line stays,
    in order, heard or not: a transcript of sung vocals misses too much to drop anything.

    Returns (indices into lines, with repeats inserted; stats).
    """
    n_lines = len(lines)
    identity = list(range(n_lines))
    words = [w for w in (_norm(h) for h in heard) if w]
    texts = [_norm(l.text) for l in lines]
    if not words or not n_lines:
        return identity, {"repeats": 0, "heard_words": len(words)}
    n = len(words)
    NEG = float("-inf")
    # dp[t][i]: best score with words[:t] consumed and line i-1 emitted last (i = 0: none).
    dp = [[NEG] * (n_lines + 1) for _ in range(n + 1)]
    back: list[list[tuple | None]] = [[None] * (n_lines + 1) for _ in range(n + 1)]
    dp[0][0] = 0.0
    spans = [(max(1, len(l.words) // 2), len(l.words) * 3 // 2 + 2) for l in lines]
    for a in range(n + 1):
        row = dp[a]
        if a < n:  # a stray transcript word
            cost = STRAY_CHAR * len(words[a])
            for i in range(n_lines + 1):
                if row[i] != NEG and row[i] - cost > dp[a + 1][i]:
                    dp[a + 1][i] = row[i] - cost
                    back[a + 1][i] = ("stray", a, i)
        if a == n:
            break
        # Best predecessor for emitting line j (state j+1) at a:
        #   forward from state i <= j: row[i] - UNHEARD_LINE * (j - (i))  (lines i..j-1 unheard)
        #   back from state i > j+1 (line i-1 >= j... i.e. i-1 >= j): row[i] - REPEAT
        pre = [(NEG, -1)] * (n_lines + 1)   # max over i <= k of row[i] + UNHEARD_LINE * i
        best = (NEG, -1)
        for i in range(n_lines + 1):
            if row[i] != NEG and row[i] + UNHEARD_LINE * i > best[0]:
                best = (row[i] + UNHEARD_LINE * i, i)
            pre[i] = best
        suf = [(NEG, -1)] * (n_lines + 2)   # max over i >= k of row[i]
        best = (NEG, -1)
        for i in range(n_lines, -1, -1):
            if row[i] > best[0]:
                best = (row[i], i)
            suf[i] = best
        for j in range(n_lines):
            fwd = pre[j][0] - UNHEARD_LINE * j if pre[j][1] >= 0 else NEG
            rep = suf[j + 1][0] - REPEAT if suf[j + 1][1] >= 0 else NEG
            start, src = (fwd, pre[j][1]) if fwd >= rep else (rep, suf[j + 1][1])
            if start == NEG:
                continue
            lo, hi = spans[j]
            for k in range(lo, min(hi, n - a) + 1):
                score, ratio = _line_score(texts[j], "".join(words[a:a + k]))
                if src >= j + 1 and ratio < MIN_REPEAT_MATCH:
                    continue  # a repeat has to be clearly heard
                total = start + score
                if total > dp[a + k][j + 1]:
                    dp[a + k][j + 1] = total
                    back[a + k][j + 1] = ("line", a, src, ratio)

    # Best end state: lines after the last emitted one are unheard.
    end = max(range(n_lines + 1), key=lambda i: dp[n][i] - UNHEARD_LINE * (n_lines - i))
    emitted: list[tuple[int, float]] = []
    t, i = n, end
    while t > 0 or i > 0:
        step = back[t][i]
        if step is None:
            break
        if step[0] == "stray":
            t = step[1]
        else:
            emitted.append((i - 1, step[3]))
            t, i = step[1], step[2]
    emitted.reverse()

    # Passes through the lyrics: a new one starts at every jump back.
    passes: list[list[int]] = [[]]
    cur = -1
    for line, _ in emitted:
        if line <= cur:
            passes.append([])
        passes[-1].append(line)
        cur = line
    order: list[int] = []
    cur = -1
    for p, run in enumerate(passes):
        last = run[-1]
        # A block is sung again whole: when the next pass starts inside this line's
        # stanza, this pass went to the stanza's end, whatever the transcript caught.
        if p + 1 < len(passes):
            nxt = passes[p + 1][0]
            if lines[nxt].stanza == lines[last].stanza:
                while last + 1 < n_lines and lines[last + 1].stanza == lines[last].stanza:
                    last += 1
        start = run[0] if p else 0
        if p and order and run[0] > order[-1]:
            start = order[-1] + 1
        order.extend(range(start, last + 1))
        cur = last
    order.extend(range(cur + 1, n_lines))
    matched = sum(1 for _, r in emitted if r >= 0.6)
    return order, {
        "repeats": len(order) - n_lines,
        "heard_words": n,
        "lines_heard": round(min(1.0, matched / n_lines), 2),
    }


def expand(lines: list[Line], order: list[int]) -> list[Line]:
    return [lines[i] for i in order]


MIN_SECONDS_PER_WORD = 0.15  # faster than anyone sings: the aligner had no room for it


def repeat_passes(order: list[int]) -> list[tuple[int, int]]:
    """(start, end) positions in order of each repeated pass: from a jump back up to the
    first line not sung before it."""
    out, top, p = [], -1, 0
    while p < len(order):
        if p and order[p] <= order[p - 1]:
            start = p
            p += 1
            while p < len(order) and order[p] <= top and order[p] > order[p - 1]:
                p += 1
            out.append((start, p))
            continue
        top = max(top, order[p])
        p += 1
    return out


def squeezed(lines: list[Line], order: list[int], timings) -> list[int]:
    """Positions in order of repeated lines that the aligner crammed into too little
    time: that repeat was a mishearing (words doubled inside a line, say)."""
    repeated = {i for i in order if order.count(i) > 1}
    out = []
    for pos, (i, times) in enumerate(zip(order, timings)):
        if i in repeated and times and times[-1][1] - times[0][0] < MIN_SECONDS_PER_WORD * len(lines[i].words):
            out.append(pos)
    return out


def drop_repeat_at(order: list[int], pos: int) -> list[int]:
    """order without the repeated pass that holds pos (or, when pos is a line's first
    time, without the next pass that sings that line again)."""
    passes = repeat_passes(order)
    for start, end in passes:
        if start <= pos < end:
            return order[:start] + order[end:]
    for start, end in passes:
        if start > pos and order[pos] in order[start:end]:
            return order[:start] + order[end:]
    return order[:passes[-1][0]] + order[passes[-1][1]:] if passes else order


def crammed(lines: list[Line], timings) -> list[int]:
    """Lines the aligner squeezed into less time than anyone sings them in."""
    return [i for i, (line, times) in enumerate(zip(lines, timings))
            if times and times[-1][1] - times[0][0] < MIN_SECONDS_PER_WORD * len(line.words)]


def stretched_lines(doc: dict) -> list[str]:
    """Lines whose timing looks wrong: far longer than their words take to sing."""
    out = []
    for line in doc.get("lines", []):
        dur = line["end"] - line["start"]
        if dur > max(8.0, 1.2 * len(line["words"])):
            out.append(f'{line["start"]:.1f}s "{line["text"][:40]}" lasts {dur:.1f}s')
    return out


# Words that mark a heading ("NEAR Protocol – Tokenized $NVDA Rap"), not a lyric.
HEADER_RE = re.compile(
    r"\b(rap|rock|ballad|anthem|remix|version|edit|mix|feat|ft|hip-?hop|lo-?fi|edm|"
    r"metal|punk|trap|drill|r&b|country|jazz|reggae|official|lyrics)\b|\s[–—|]\s",
    re.IGNORECASE,
)
HEARD_WINDOW = 80  # transcript words the opening lines are looked for in


def heard_ratio(line: Line, heard: list[str], limit: int = HEARD_WINDOW) -> float:
    """How well the line matches its best span of the transcript's first words (0..1)."""
    text = _norm(line.text)
    words = [w for w in (_norm(h) for h in heard[:limit]) if w]
    n = len(line.words)
    best = 0.0
    for a in range(len(words)):
        for k in range(max(1, n // 2), n + n // 2 + 2):
            if a + k > len(words):
                break
            best = max(best, SequenceMatcher(None, text, "".join(words[a:a + k]), autojunk=False).ratio())
    return best


def leading_headers(lines: list[Line], heard: list[str], title: str | None = None) -> list[int]:
    """Opening lines that are a heading, not lyrics: before any line that was heard,
    looking like a heading (genre words, "Title – subtitle", or the song's title), and
    not heard themselves. At most two. Anything less certain stays."""
    if not heard:
        return []
    out = []
    for i, line in enumerate(lines[:2]):
        if heard_ratio(line, heard) >= 0.45:
            break  # sung: the lyrics have started
        looks = bool(HEADER_RE.search(line.text)) or (title and _norm(title) in _norm(line.text))
        if not looks:
            break
        out.append(i)
    return out


def split_long_lines(lines: list[Line], timings, max_words: int = 12):
    """Lines too long to read at a glance (lyrics pasted without line breaks), cut into
    pieces where the singer pauses, preferring a capital letter or punctuation. Display
    only: every word and its timing stays. Returns (lines, timings)."""
    out_lines, out_times = [], []
    for line, times in zip(lines, timings):
        words = line.words
        if len(words) <= max_words + 2:
            out_lines.append(line)
            out_times.append(times)
            continue
        start = 0
        while len(words) - start > max_words + 2:
            best_k, best_score = start + max_words, float("-inf")
            for k in range(start + 5, start + max_words + 1):
                if len(words) - k < 4:
                    break
                # A capital is where a line of the original lyrics began; a pause can
                # also be the aligner's noise, so it counts for less.
                score = min(0.6, times[k][0] - times[k - 1][1])
                if words[k][:1].isupper():
                    score += 1.0
                if words[k - 1][-1:] in ",.;:!?…—":
                    score += 0.4
                score -= 0.03 * abs((k - start) - 8)  # pieces of about 8 words read best
                if score > best_score:
                    best_k, best_score = k, score
            chunk = words[start:best_k]
            out_lines.append(Line(text=" ".join(chunk), section=line.section, words=chunk, stanza=line.stanza))
            out_times.append(times[start:best_k])
            start = best_k
        chunk = words[start:]
        out_lines.append(Line(text=" ".join(chunk), section=line.section, words=chunk, stanza=line.stanza))
        out_times.append(times[start:])
    return out_lines, out_times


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
