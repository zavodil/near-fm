"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { getKaraokeSongs } from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import { KaraokeQueue } from "@/components/karaoke/KaraokeQueue";
import type { Song } from "@/types";

const STEPS = [
  {
    title: "The voice steps back",
    desc: "The vocals are taken out of the mix, leaving the music with a faint hint of the melody to follow.",
  },
  {
    title: "The words light up",
    desc: "Full-screen lyrics, timed word by word to the original singer, with a countdown before each verse.",
  },
  {
    title: "Sing",
    desc: "On your phone, laptop or TV. Turn on guide vocals if you need help, pick up where you paused, or sing a whole playlist.",
  },
];

function MicIcon({ className }: { className?: string }) {
  return (
    <svg className={className} fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={1.6}>
      <path strokeLinecap="round" strokeLinejoin="round" d="M12 18.75a6 6 0 0 0 6-6v-1.5m-6 7.5a6 6 0 0 1-6-6v-1.5m6 7.5v3.75m-3.75 0h7.5M12 15.75a3 3 0 0 1-3-3V4.5a3 3 0 1 1 6 0v8.25a3 3 0 0 1-3 3Z" />
    </svg>
  );
}

export default function KaraokePage() {
  const { user } = useAuth();
  const [songs, setSongs] = useState<Song[] | null>(null);
  const [error, setError] = useState("");
  const [singFrom, setSingFrom] = useState<number | null>(null);

  useEffect(() => {
    getKaraokeSongs().then(setSongs).catch((e) => setError(e?.message || "Could not load karaoke songs"));
  }, []);

  const canMake = !!(user?.is_premium || user?.is_admin);

  return (
    <div className="max-w-5xl mx-auto px-4 py-10 space-y-10">
      {singFrom !== null && songs && (
        <KaraokeQueue songs={songs} startIndex={singFrom} onClose={() => setSingFrom(null)} />
      )}

      {/* Hero */}
      <section className="text-center space-y-4">
        <div className="inline-flex items-center justify-center w-14 h-14 rounded-2xl bg-gradient-to-br from-purple-600/30 to-cyan-500/30 border border-purple-400/20">
          <MicIcon className="w-7 h-7 text-purple-200" />
        </div>
        <h1 className="text-4xl sm:text-5xl font-bold text-gradient tracking-tight">Karaoke</h1>
        <p className="text-slate-400 text-lg max-w-2xl mx-auto">
          Any song on near.fm can become karaoke: the vocals step back, the lyrics fill the screen
          and light up word by word as they are sung. Open it and sing.
        </p>
        {songs && songs.length > 0 && (
          <button
            onClick={() => setSingFrom(0)}
            className="inline-flex items-center gap-2 px-6 py-3 rounded-full bg-gradient-to-r from-purple-600 to-cyan-500 text-white font-medium shadow-lg shadow-purple-900/40 hover:opacity-90 transition"
          >
            <MicIcon className="w-5 h-5" />
            Sing them all
          </button>
        )}
      </section>

      {/* How it works */}
      <section className="grid grid-cols-1 sm:grid-cols-3 gap-4">
        {STEPS.map((s, i) => (
          <div key={s.title} className="glass-card rounded-2xl p-5 space-y-2">
            <div className="text-xs text-purple-300/80 font-medium">{i + 1}</div>
            <div className="font-semibold text-white">{s.title}</div>
            <div className="text-sm text-slate-400">{s.desc}</div>
          </div>
        ))}
      </section>

      {/* Premium: make karaoke */}
      <section className="glass-card rounded-2xl p-6 flex flex-col sm:flex-row sm:items-center gap-4">
        <span className="text-cyan-400 text-2xl shrink-0">✦</span>
        <div className="flex-1 space-y-1">
          <div className="font-semibold text-white">Make karaoke out of any song</div>
          <div className="text-sm text-slate-400">
            {canMake
              ? "You have Premium: open any song with lyrics and press “Make karaoke” — 3 songs a week. Each is ready in about 3 minutes, and then everyone can sing it."
              : "Premium members turn any song with lyrics into karaoke with one click on the song page — 3 songs a week. Each is ready in about 3 minutes, and then everyone can sing it."}
          </div>
        </div>
        {!canMake && (
          <Link href="/premium" className="shrink-0 px-5 py-2.5 rounded-xl text-sm font-medium bg-gradient-to-r from-purple-600 to-cyan-500 text-white hover:opacity-90 text-center">
            Get Premium
          </Link>
        )}
      </section>

      {/* All karaoke songs */}
      <section className="space-y-4">
        <h2 className="text-xl font-bold text-white">
          Ready to sing{songs && songs.length > 0 && <span className="text-slate-500 font-normal"> · {songs.length}</span>}
        </h2>
        {error && <p className="text-red-400 text-sm">{error}</p>}
        {!songs && !error && (
          <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 gap-4">
            {Array.from({ length: 4 }).map((_, i) => <div key={i} className="aspect-square rounded-2xl skeleton" />)}
          </div>
        )}
        {songs && songs.length === 0 && (
          <p className="text-slate-500 text-center py-10">No karaoke songs yet.</p>
        )}
        {songs && songs.length > 0 && (
          <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 gap-4">
            {songs.map((song, i) => (
              <div key={song.uuid} className="group">
                <button
                  onClick={() => setSingFrom(i)}
                  className="relative w-full aspect-square rounded-2xl overflow-hidden ring-1 ring-white/[0.06] block"
                  aria-label={`Sing ${song.title}`}
                >
                  {song.cover_image_url ? (
                    // eslint-disable-next-line @next/next/no-img-element
                    <img src={song.cover_image_url} alt="" className="w-full h-full object-cover group-hover:scale-105 transition duration-300" />
                  ) : (
                    <div className="w-full h-full bg-gradient-to-br from-purple-900/60 to-cyan-900/60" />
                  )}
                  <div className="absolute inset-0 bg-black/30 opacity-0 group-hover:opacity-100 transition flex items-center justify-center">
                    <span className="w-14 h-14 rounded-full bg-gradient-to-br from-purple-600 to-cyan-500 flex items-center justify-center shadow-xl">
                      <MicIcon className="w-7 h-7 text-white" />
                    </span>
                  </div>
                  <span className="absolute top-2 left-2 px-2 py-0.5 rounded-full bg-black/60 text-[10px] uppercase tracking-wider text-purple-200 flex items-center gap-1">
                    <MicIcon className="w-3 h-3" /> Karaoke
                  </span>
                </button>
                <Link href={`/song/${song.uuid}`} className="mt-2 block text-sm text-white hover:text-purple-300 truncate">
                  {song.title}
                </Link>
                <p className="text-xs text-slate-500 truncate">{song.uploader_display_name || song.uploader_account_id}</p>
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
