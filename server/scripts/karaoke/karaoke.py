#!/usr/bin/env python3
"""Karaoke assets for a song: an instrumental (vocals removed) and word-timed lyrics.

  karaoke.py --song UUID --out DIR [--api https://api.near.fm]
  karaoke.py --audio-url URL --lyrics-file FILE --out DIR [--language en]
  karaoke.py --remix --out DIR   (rebuild track.mp3/guide.mp3 from DIR's stems)

Writes DIR/track.mp3 (what karaoke plays), DIR/guide.mp3 (the same with clear vocals), DIR/instrumental.mp3, DIR/vocals.mp3 and,
last, DIR/karaoke.json, each via a temp file and a rename, so a poller that waits for
karaoke.json sees complete files.

Steps: download -> Demucs (two stems: vocals / no_vocals) -> track.mp3 -> align the
song's own lyrics to the vocals stem with stable-ts (Whisper) -> karaoke.json.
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

from lyrics import alignment_text, build_doc, map_timings, parse_lyrics

UA = "near-fm-karaoke/1"
DEMUCS_MODEL = os.environ.get("DEMUCS_MODEL", "htdemucs")
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "base")
WHISPER_DIR = os.environ.get("WHISPER_DIR")  # baked into the image


def log(msg: str) -> None:
    print(f"[karaoke] {msg}", file=sys.stderr, flush=True)


def http_get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=180) as r:
        return r.read()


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


def align(vocals: str, text: str, language: str) -> list[tuple[str, float, float]]:
    import stable_whisper  # heavy: import only when aligning

    model = stable_whisper.load_model(WHISPER_MODEL, device="cpu", download_root=WHISPER_DIR)
    result = model.align(vocals, text, language=language, original_split=True)
    return [(w.word, float(w.start), float(w.end)) for w in result.all_words()]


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

    lines = parse_lyrics(raw_lyrics)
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
        aligned = align(vocals, alignment_text(lines), language)
        log(f"aligned {len(aligned)} words in {time.time() - t1:.0f}s")

        timings = map_timings(lines, aligned)
        if timings is None:
            log("ERROR: alignment returned no words")
            return 1

        doc = build_doc(lines, timings, {
            "song_uuid": args.song,
            "language": language,
            "duration": duration_of(inst),
            "track": "track.mp3",
            "guide": "guide.mp3",
            "instrumental": "instrumental.mp3",
            "vocals": "vocals.mp3",
            "models": {"separation": DEMUCS_MODEL, "alignment": f"stable-ts/whisper-{WHISPER_MODEL}"},
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        })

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
