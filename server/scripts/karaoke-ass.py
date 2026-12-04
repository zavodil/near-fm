#!/usr/bin/env python3
"""karaoke.json -> ASS subtitles for generate-video.sh (1280x720), laid out like the
site's karaoke mode: the current line big, its words filling in as they are sung, the
next line small below it, countdown dots before a line that follows a long gap, and a
header (KARAOKE, title, artist) next to the cover thumbnail ffmpeg draws at 40,36.

  karaoke-ass.py KARAOKE_JSON OUT_ASS TITLE ARTIST

Leaves the bottom of the frame to the equalizer.
"""
import json
import sys

LEAD, GAP = 0.25, 3.0          # same as the site: a line shows LEAD s early; GAP s is a long wait
LINE_Y, DOTS_Y = 320, 200      # centre of the lyrics block, countdown dots
# ASS colours are &HAABBGGRR.
SUNG, UNSUNG, DIM = "&H00FC84C0", "&H00FFFFFF", "&H00A8A8A8"   # #c084fc, white, grey


def ts(t: float) -> str:
    t = max(0.0, t)
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


def esc(s: str) -> str:
    return s.replace("\\", "/").replace("{", "(").replace("}", ")").replace("\n", " ")


def build(doc: dict, title: str, artist: str) -> str:
    lines, dur = doc["lines"], float(doc["duration"])
    out = [
        "[Script Info]", "ScriptType: v4.00+", "PlayResX: 1280", "PlayResY: 720", "WrapStyle: 0",
        "ScaledBorderAndShadow: yes", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Big,Inter,58,{SUNG},{UNSUNG},&H00140A1E,&H96000000,1,0,0,0,100,100,0,0,1,2.5,3,5,90,90,0,1",
        f"Style: Hdr,Inter,22,{UNSUNG},{UNSUNG},&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1",
        f"Style: Dots,Inter,30,{SUNG},{SUNG},&H00000000,&H00000000,1,0,0,0,100,100,6,0,1,0,0,5,0,0,0,1",
        "", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    whole = f"{ts(0)},{ts(dur)}"
    out.append(f"Dialogue: 1,{whole},Hdr,,0,0,0,,{{\\pos(128,36)\\fs15\\fsp3\\c{SUNG}&}}KARAOKE")
    out.append(f"Dialogue: 1,{whole},Hdr,,0,0,0,,{{\\pos(128,56)\\fs28\\b1}}{esc(title)}")
    out.append(f"Dialogue: 1,{whole},Hdr,,0,0,0,,{{\\pos(128,92)\\fs19\\c&H00B0B0B0&}}{esc(artist)}")
    out.append(f"Dialogue: 1,{whole},Hdr,,0,0,0,,{{\\an9\\pos(1240,36)\\fs20\\c&H00B0B0B0&}}near.fm")

    # When each line is the big one: from its start (minus LEAD), or, after a long
    # instrumental gap, from 1 s after the previous line ended (countdown shown).
    starts = []
    for i, line in enumerate(lines):
        if i == 0:
            starts.append(0.0)
        elif line["start"] - lines[i - 1]["end"] > GAP:
            starts.append(lines[i - 1]["end"] + 1)
        else:
            starts.append(line["start"] - LEAD)
    for i, line in enumerate(lines):
        a = starts[i]
        b = starts[i + 1] if i + 1 < len(lines) else min(dur, line["end"] + 2.5)
        if b <= a:
            continue
        parts, cur = [], a
        for w in line["words"]:
            gap = round((w["start"] - cur) * 100)
            if gap > 0:
                parts.append(f"{{\\k{gap}}}")
            k = max(1, round((w["end"] - w["start"]) * 100))
            parts.append(f"{{\\kf{k}}}{esc(w['text'])} ")
            cur = w["start"] + k / 100
        nxt = lines[i + 1]["text"] if i + 1 < len(lines) else ""
        # The next line rides in the same event (below a spacer) so wrapping never makes
        # the two overlap; a never-reached \k keeps it in the dim colour.
        small = (f"\\N{{\\fs16}}\\h\\N{{\\k999999\\fs34\\b0\\bord0\\shad0\\1c{DIM}&\\2c{DIM}&}}{esc(nxt)}"
                 if nxt else "")
        out.append(f"Dialogue: 0,{ts(a)},{ts(b)},Big,,0,0,0,,{{\\an5\\pos(640,{LINE_Y})}}" + "".join(parts) + small)
        # Countdown dots in the last 3 s of a long wait.
        if line["start"] - a > 1.5:
            for n in (3, 2, 1):
                s0, s1 = max(a, line["start"] - n), line["start"] - n + 1
                if s1 <= a:
                    continue
                dots = "".join((f"{{\\1c{SUNG}&}}" if k < 4 - n else "{\\1c&H00404040&}") + "●" for k in range(3))
                out.append(f"Dialogue: 2,{ts(s0)},{ts(min(s1, line['start']))},Dots,,0,0,0,,"
                           f"{{\\an5\\pos(640,{DOTS_Y})}}{dots}")
    return "\n".join(out) + "\n"


def main() -> int:
    if len(sys.argv) != 5:
        print(__doc__, file=sys.stderr)
        return 2
    with open(sys.argv[1], encoding="utf-8") as f:
        doc = json.load(f)
    if not doc.get("lines"):
        print("ERROR: karaoke.json has no lines", file=sys.stderr)
        return 1
    with open(sys.argv[2], "w", encoding="utf-8") as f:
        f.write(build(doc, sys.argv[3], sys.argv[4]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
