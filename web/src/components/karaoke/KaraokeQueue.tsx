"use client";

import { useEffect, useState } from "react";
import type { Song } from "@/types";
import { KaraokeMode, fetchKaraoke, type KaraokeDoc } from "./KaraokeMode";

/**
 * Karaoke through a list of songs (a playlist, the karaoke page): each song's karaoke
 * mode in turn, moving on to the next when one ends. `songs` should hold only songs
 * with a karaoke version; one whose data cannot be loaded is skipped.
 */
export function KaraokeQueue({
  songs,
  startIndex = 0,
  onClose,
}: {
  songs: Song[];
  startIndex?: number;
  onClose: () => void;
}) {
  const [idx, setIdx] = useState(startIndex);
  const [step, setStep] = useState<1 | -1>(1); // which way to skip a song that fails to load
  const [loaded, setLoaded] = useState<{ uuid: string; doc: KaraokeDoc | null } | null>(null);
  const song = songs[idx];

  useEffect(() => {
    if (!song) return;
    let cancelled = false;
    fetchKaraoke(song.uuid).then((doc) => { if (!cancelled) setLoaded({ uuid: song.uuid, doc }); });
    return () => { cancelled = true; };
  }, [song]);

  const doc = loaded?.uuid === song?.uuid ? loaded.doc : undefined;

  // No karaoke data after all: skip it.
  useEffect(() => {
    if (doc !== null) return;
    const to = idx + step;
    if (to >= 0 && to < songs.length) setIdx(to);
    else onClose();
  }, [doc, idx, step, songs.length, onClose]);

  if (!song) return null;
  if (!doc) {
    return (
      <div className="fixed inset-0 z-[200] flex items-center justify-center bg-[#05010f] text-white/60">
        <div className="flex flex-col items-center gap-3">
          <div className="w-8 h-8 rounded-full border-2 border-purple-400/30 border-t-purple-400 animate-spin" />
          <div className="text-sm">{song.title}</div>
        </div>
      </div>
    );
  }

  const go = (to: number) => { setStep(to > idx ? 1 : -1); setIdx(to); };
  return (
    <KaraokeMode
      key={song.uuid}
      uuid={song.uuid}
      doc={doc}
      title={song.title}
      artist={song.uploader_display_name || song.uploader_account_id}
      cover={song.cover_image_url}
      onClose={onClose}
      onPrev={idx > 0 ? () => go(idx - 1) : undefined}
      onNext={idx + 1 < songs.length ? () => go(idx + 1) : undefined}
      upNext={songs[idx + 1]?.title ?? null}
      position={songs.length > 1 ? `${idx + 1} / ${songs.length}` : undefined}
      fromStart={idx !== startIndex}
    />
  );
}
