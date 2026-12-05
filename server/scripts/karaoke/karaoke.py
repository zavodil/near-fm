#!/usr/bin/env python3
"""Karaoke assets for a song: an instrumental (vocals removed) and word-timed lyrics.

  karaoke.py --song UUID --out DIR [--api https://api.near.fm]
  karaoke.py --audio-url URL --lyrics-file FILE --out DIR [--language en]
  karaoke.py --remix --out DIR   (rebuild track.mp3/guide.mp3 from DIR's stems)

Writes DIR/track.mp3 (what karaoke plays), DIR/guide.mp3 (the same with clear vocals), DIR/instrumental.mp3, DIR/vocals.mp3 and,
last, DIR/karaoke.json, each via a temp file and a rename, so a poller that waits for
karaoke.json sees complete files.

Steps: download -> Demucs (two stems: vocals / no_vocals) -> track.mp3 -> transcribe the
vocals (Whisper) to find lines sung more often than written -> align the song's own
lyrics, repeats included, to the vocals with stable-ts -> karaoke.json.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime, timezone

from lyrics import (alignment_text, build_doc, drop_repeat_at, expand, leading_headers, map_timings,
                    crammed, parse_lyrics, split_long_lines, squeezed, stretched_lines, sung_order)

UA = "near-fm-karaoke/1"
MAX_DOWNLOAD = 100 * 1024 * 1024  # audio URLs come from users
DEMUCS_MODEL = os.environ.get("DEMUCS_MODEL", "htdemucs")
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "base")
WHISPER_DIR = os.environ.get("WHISPER_DIR")  # baked into the image


def log(msg: str) -> None:
    print(f"[karaoke] {msg}", file=sys.stderr, flush=True)


def http_get(url: str) -> bytes:
    if not url.lower().startswith(("https://", "http://")):
        raise ValueError(f"not a web URL: {url[:80]}")
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=180) as r:
        data = r.read(MAX_DOWNLOAD + 1)
    if len(data) > MAX_DOWNLOAD:
        raise ValueError("file too large")
    return data


def fetch_song(api: str, uuid: str) -> dict:
    data = json.loads(http_get(f"{api.rstrip('/')}/api/songs/{uuid}"))
    return data.get("song", data)


def separate(audio: str, workdir: str) -> tuple[str, str]:
    """Demucs two-stem split; returns (vocals.mp3, no_vocals.mp3)."""
    subprocess.run(
        [sys.executable, "-m", "demucs", "--two-stems", "vocals", "-n", DEMUCS_MODEL,
         "--mp3", "--mp3-bitrate", "192", "-o", workdir, audio],
        check=True,
    )
    stem_dir = os.path.join(workdir, DEMUCS_MODEL, os.path.splitext(os.path.basename(audio))[0])
    vocals = os.path.join(stem_dir, "vocals.mp3")
    inst = os.path.join(stem_dir, "no_vocals.mp3")
    for p in (vocals, inst):
        if not os.path.getsize(p):
            raise RuntimeError(f"Demucs produced an empty {p}")
    return vocals, inst


# The karaoke track: the instrumental plus the vocals at 10%, muffled (low-passed, with a
# short echo) so words are hard to make out. Many AI mixes duck the music under the
# voice, and a fully removed voice leaves audible holes; this hum fills them.
MUFFLED = "lowpass=f=1200,lowpass=f=1200,aecho=0.8:0.7:60|120:0.35|0.25,volume=0.10"
TRACK_FILTER = f"[1:a]{MUFFLED}[v];[0:a][v]amix=inputs=2:normalize=0,alimiter=limit=0.95"
# The "guide vocals" variant: the same track plus the clear vocals at 40%. A separate,
# pre-mixed file (the player swaps between the two) rather than a second player kept in
# step with the first: two players drift apart by tens of ms and that is heard.
GUIDE_FILTER = (
    f"[1:a]asplit=2[a][b];[a]{MUFFLED}[v];[b]volume=0.40[d];"
    "[0:a][v][d]amix=inputs=3:normalize=0,alimiter=limit=0.95"
)


def mix(inst: str, vocals: str, graph: str, out: str) -> str:
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", inst, "-i", vocals, "-filter_complex", graph,
         "-c:a", "libmp3lame", "-b:a", "192k", out],
        check=True,
    )
    return out


def remix(out_dir: str) -> int:
    """Rebuild track.mp3 and guide.mp3 of an existing karaoke version from its stems."""
    path = os.path.join(out_dir, "karaoke.json")
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    inst, vocals = (os.path.join(out_dir, doc[k]) for k in ("instrumental", "vocals"))
    with tempfile.TemporaryDirectory(prefix="nearfm-karaoke.") as tmp:
        place(mix(inst, vocals, TRACK_FILTER, os.path.join(tmp, "t.mp3")), out_dir, "track.mp3")
        place(mix(inst, vocals, GUIDE_FILTER, os.path.join(tmp, "g.mp3")), out_dir, "guide.mp3")
    doc["track"], doc["guide"] = "track.mp3", "guide.mp3"
    tmp_json = os.path.join(out_dir, ".karaoke.json.tmp")
    with open(tmp_json, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)
    os.replace(tmp_json, path)
    log(f"remixed {out_dir}")
    return 0


def load_whisper():
    import stable_whisper  # heavy: import only when needed

    return stable_whisper.load_model(WHISPER_MODEL, device="cpu", download_root=WHISPER_DIR)


def transcribe(model, vocals: str, language: str) -> list[str]:
    """What is actually sung, word by word (rough: used only to find repeated lines)."""
    # temperature=0: no random retries, so the same song always gives the same result.
    result = model.transcribe(vocals, language=language, condition_on_previous_text=False,
                              temperature=0, verbose=None)
    return [w.word for w in result.all_words()]


def align(model, vocals: str, text: str, language: str, **opts) -> list[tuple[str, float, float]]:
    result = model.align(vocals, text, language=language, original_split=True, **opts)
    return [(w.word, float(w.start), float(w.end)) for w in result.all_words()]


def align_lines(model, vocals: str, lines, language: str):
    """Word timings for the lines. stable-ts's silence suppression sometimes packs the
    lines of a quiet intro into a fraction of a second; when lines come out crammed,
    align again without it and keep whichever result has fewer."""
    text = alignment_text(lines)
    timings = map_timings(lines, align(model, vocals, text, language))
    if timings is None:
        return None
    bad = crammed(lines, timings)
    if bad:
        retry = map_timings(lines, align(model, vocals, text, language, suppress_silence=False))
        if retry is not None and len(crammed(lines, retry)) < len(bad):
            log(f"crammed lines {len(bad)} -> {len(crammed(lines, retry))} without silence suppression")
            return retry
    return timings


def duration_of(path: str) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    return round(float(out), 3)


def place(src: str, out_dir: str, name: str) -> None:
    tmp = os.path.join(out_dir, f".{name}.tmp")
    shutil.copyfile(src, tmp)
    os.replace(tmp, os.path.join(out_dir, name))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--song", help="song uuid (audio, lyrics and language come from the API)")
    ap.add_argument("--api", default="https://api.near.fm")
    ap.add_argument("--audio-url")
    ap.add_argument("--lyrics-file")
    ap.add_argument("--language", help="ISO code, e.g. en (default: the song's, else en)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--remix", action="store_true", help="only rebuild track.mp3/guide.mp3 in --out")
    args = ap.parse_args()
    if args.remix:
        return remix(args.out)

    song = {}
    if args.song:
        song = fetch_song(args.api, args.song)
        audio_url, raw_lyrics = song.get("audio_url"), song.get("lyrics") or ""
    else:
        if not (args.audio_url and args.lyrics_file):
            ap.error("give --song, or --audio-url and --lyrics-file")
        audio_url = args.audio_url
        with open(args.lyrics_file, encoding="utf-8") as f:
            raw_lyrics = f.read()
    language = args.language or song.get("language_code") or "en"
    if not audio_url:
        log("ERROR: song has no audio_url")
        return 1

    title = song.get("title")
    lines = parse_lyrics(raw_lyrics, title)
    if not lines:
        log("ERROR: no singable lyrics")
        return 1

    os.makedirs(args.out, exist_ok=True)
    t0 = time.time()
    with tempfile.TemporaryDirectory(prefix="nearfm-karaoke.") as tmp:
        audio = os.path.join(tmp, "source.mp3")
        with open(audio, "wb") as f:
            f.write(http_get(audio_url))
        log(f"downloaded {os.path.getsize(audio) // 1024} KiB, {len(lines)} lyric lines, language={language}")

        vocals, inst = separate(audio, tmp)
        track = mix(inst, vocals, TRACK_FILTER, os.path.join(tmp, "track.mp3"))
        guide = mix(inst, vocals, GUIDE_FILTER, os.path.join(tmp, "guide.mp3"))
        log(f"separated in {time.time() - t0:.0f}s")

        t1 = time.time()
        model = load_whisper()
        heard = transcribe(model, vocals, language)
        # A heading above the lyrics that is not sung ("Artist – Song Rap").
        headers = leading_headers(lines, heard, title)
        left_out = [lines[i].text for i in headers]
        if left_out:
            log("not sung, left out: " + "; ".join(left_out))
            lines = [l for i, l in enumerate(lines) if i not in headers]
        order, structure = sung_order(lines, heard)
        if left_out:
            structure["left_out"] = left_out
        log(f"heard {len(heard)} words in {time.time() - t1:.0f}s; {structure}")

        t1 = time.time()
        written = lines
        # A repeat the aligner had to cram in is wrong: drop that pass and align again.
        for _ in range(8):
            lines = expand(written, order)
            timings = align_lines(model, vocals, lines, language)
            bad = squeezed(written, order, timings) if timings and len(order) > len(written) else []
            if not bad:
                break
            log(f"dropping a repeat: {lines[bad[0]].text[:40]!r} got {timings[bad[0]][-1][1] - timings[bad[0]][0][0]:.2f}s")
            order = drop_repeat_at(order, bad[0])
        else:  # still crammed after every retry: the lyrics as written
            order = list(range(len(written)))
            lines = written
            timings = align_lines(model, vocals, lines, language)
        structure = {**structure, "repeats": len(order) - len(written)}
        log(f"aligned {len(lines)} lines in {time.time() - t1:.0f}s")
        if timings is None:
            log("ERROR: alignment returned no words")
            return 1
        # Verses pasted as one line: shown in readable pieces, cut where the singer pauses.
        lines, timings = split_long_lines(lines, timings)

        doc = build_doc(lines, timings, {
            "song_uuid": args.song,
            "language": language,
            "duration": duration_of(inst),
            "track": "track.mp3",
            "guide": "guide.mp3",
            "instrumental": "instrumental.mp3",
            "vocals": "vocals.mp3",
            "structure": structure,
            "models": {"separation": DEMUCS_MODEL, "alignment": f"stable-ts/whisper-{WHISPER_MODEL}"},
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        })

        review = stretched_lines(doc)
        if review:
            doc["review"] = review
            log("WARNING: check these lines' timing: " + "; ".join(review))

        place(track, args.out, "track.mp3")
        place(guide, args.out, "guide.mp3")
        place(inst, args.out, "instrumental.mp3")
        place(vocals, args.out, "vocals.mp3")
        json_tmp = os.path.join(args.out, ".karaoke.json.tmp")
        with open(json_tmp, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=1)
        os.replace(json_tmp, os.path.join(args.out, "karaoke.json"))

    log(f"OK in {time.time() - t0:.0f}s: {args.out}")
    print("OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
