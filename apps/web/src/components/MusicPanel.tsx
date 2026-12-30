"use client";

import React, { useEffect, useState } from "react";
import { Music, Loader2, AlertCircle, RefreshCw, Copy, Check } from "lucide-react";

export interface MusicState {
  enabled: boolean;
  /** 0..1, applied identically in the preview and the export. */
  volume: number;
  track: {
    id: string;
    title: string;
    artist: string;
    genre?: string;
    mood: string;
    energy: string;
    source: string;
    source_url: string;
    license: string;
    license_url: string;
    credit: string;
  } | null;
  reason: string;
  selected_by: string;
  error: string;
  /** The clip's music profile and the popular song (reference only) whose vibe it follows, if any. */
  profile?: { moods: string[]; energy: string; genres: string[]; topics: string[]; trend_vibe: string; trend_reference: string };
  trend_source?: string;
  /** How well the chosen track matched, and the next best tracks. */
  match?: { score: number; parts: Record<string, number>; runners_up: string[] };
  /** Title the AI wanted when a different track had to be used because its source was too slow. */
  substituted_for?: string;
  /** True only when the music file for this clip really exists. */
  ready?: boolean;
  /** Prepared (cut, faded, ducked) music bed for this clip; null until it is ready. */
  url: string | null;
}

interface MusicPanelProps {
  projectId: string;
  clipId: string;
  music: MusicState | null;
  onMusicChange: (music: MusicState) => void;
}

/** Auto background music for one clip: ON/OFF, volume, the chosen track and its licence. */
export const MusicPanel: React.FC<MusicPanelProps> = ({ projectId, clipId, music, onMusicChange }) => {
  const [busy, setBusy] = useState(false);
  const [requestError, setRequestError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [volume, setVolume] = useState(music?.volume ?? 0.5);
  const [progress, setProgress] = useState<{ stage: string; label: string; received: number; total: number } | null>(null);

  // While a request is running, show what the backend is doing (choosing, downloading N%, mixing)
  useEffect(() => {
    if (!busy) {
      setProgress(null);
      return;
    }
    const timer = setInterval(async () => {
      try {
        const res = await fetch(`/api/projects/${projectId}/clips/${clipId}/music/status`);
        if (res.ok) setProgress((await res.json()).progress);
      } catch {}
    }, 700);
    return () => clearInterval(timer);
  }, [busy, projectId, clipId]);

  useEffect(() => {
    setVolume(music?.volume ?? 0.5);
    setRequestError(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [clipId]);

  const update = async (payload: Record<string, unknown>) => {
    setBusy(true);
    setRequestError(null);
    try {
      const res = await fetch(`/api/projects/${projectId}/clips/${clipId}/music`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.music) throw new Error(data.detail || `Music request failed (HTTP ${res.status}).`);
      onMusicChange(data.music);
    } catch (err) {
      setRequestError(err instanceof Error ? err.message : "Music request failed.");
    } finally {
      setBusy(false);
    }
  };

  const enabled = !!music?.enabled;
  const error = requestError || (enabled ? music?.error : "") || "";
  const ready = enabled && !!music?.ready && !!music?.url && !music?.error;
  const track = ready ? music?.track : null;

  let progressText = "";
  if (busy) {
    if (!progress) progressText = "Preparing...";
    else if (progress.stage === "downloading") {
      const mb = (n: number) => (n / 1048576).toFixed(1);
      progressText = progress.total
        ? `Downloading ${progress.label}: ${Math.min(100, Math.round((progress.received / progress.total) * 100))}% (${mb(progress.received)} / ${mb(progress.total)} MB)`
        : `Downloading ${progress.label}: ${mb(progress.received)} MB`;
    } else if (progress.stage === "searching") progressText = `Looking for ${progress.label}...`;
    else progressText = `${progress.label}...`;
  }

  const copyCredit = async () => {
    if (!track) return;
    try {
      await navigator.clipboard.writeText(track.credit);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {}
  };

  return (
    <div className="p-4 rounded-xl bg-white/[0.03] border border-white/[0.08] space-y-3">
      <div className="flex items-center justify-between gap-2">
        <label className="text-xs font-semibold uppercase tracking-wider text-gray-400 flex items-center gap-1.5">
          <Music className="w-3.5 h-3.5 text-purple-400" />
          Auto Background Music
        </label>
        <button
          onClick={() => update({ enabled: !enabled })}
          disabled={busy}
          role="switch"
          aria-checked={enabled}
          data-testid="music-toggle"
          className={`px-3 py-1.5 rounded-lg text-[11px] font-bold uppercase tracking-wide flex items-center gap-1.5 border transition disabled:opacity-60 ${
            enabled
              ? "bg-purple-600/30 border-purple-500 text-purple-100"
              : "bg-white/5 border-white/10 text-gray-400 hover:text-white"
          }`}
        >
          {busy && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
          {busy ? "Working..." : !enabled ? "Auto Music OFF" : ready ? "Auto Music ON" : "Auto Music ON · no music yet"}
        </button>
      </div>

      {busy && (
        <p data-testid="music-progress" className="text-[11px] text-purple-200 flex items-center gap-1.5">
          <Loader2 className="w-3.5 h-3.5 shrink-0 animate-spin" />
          {progressText}
        </p>
      )}

      {error && !busy && (
        <div data-testid="music-error" className="text-[11px] text-amber-300 flex items-start gap-1.5">
          <AlertCircle className="w-3.5 h-3.5 shrink-0 mt-0.5" />
          <div className="min-w-0 space-y-1.5">
            <p className="break-words">{error} You can still export; the video will have no music.</p>
            {enabled && (
              <button
                onClick={() => update({ enabled: true })}
                data-testid="music-retry"
                className="px-2 py-1 rounded-lg bg-amber-500/20 hover:bg-amber-500/30 border border-amber-500/40 text-[10px] font-semibold text-amber-200 flex items-center gap-1"
              >
                <RefreshCw className="w-3 h-3" /> Retry
              </button>
            )}
          </div>
        </div>
      )}

      {track && (
        <div data-testid="music-track" className="text-xs space-y-1.5">
          <div className="flex items-start justify-between gap-2">
            <div className="min-w-0">
              <p className="text-white font-semibold truncate">
                {track.title} <span className="text-slate-400 font-normal">· {track.artist}</span>
              </p>
              <p className="text-[11px] text-slate-400">
                {track.genre ? `${track.genre} · ` : ""}{track.mood}, {track.energy} energy
                {music?.selected_by === "gemini" ? " · picked by AI" : music?.selected_by === "rules" ? " · picked by rules" : ""}
                {music?.match ? ` · match ${Math.round(music.match.score)}` : ""}
              </p>
            </div>
            <button
              onClick={() => update({ repick: true })}
              disabled={busy}
              title="Let the AI pick again"
              className="shrink-0 px-2 py-1 rounded-lg bg-white/[0.06] hover:bg-white/[0.12] border border-white/[0.08] text-[10px] font-semibold text-slate-300 flex items-center gap-1 disabled:opacity-50"
            >
              <RefreshCw className="w-3 h-3" /> Re-pick
            </button>
          </div>
          {music?.substituted_for && (
            <p data-testid="music-substituted" className="text-[11px] text-amber-200">
              The AI picked &quot;{music.substituted_for}&quot;, but its source was too slow, so this similar track is used instead.
            </p>
          )}
          {music?.reason && <p className="text-[11px] text-slate-300 italic">{music.reason}</p>}
          {music?.profile?.trend_reference && (
            <p data-testid="music-trend" className="text-[11px] text-slate-400">
              Trend reference ({music.trend_source}): {music.profile.trend_reference}. That song is copyrighted and is not
              used;{" "}
              {track.genre === music.profile.trend_vibe
                ? `this licensed track has a similar ${music.profile.trend_vibe} vibe.`
                : `its ${music.profile.trend_vibe} vibe counted in the scoring, but ${track.genre} fits this clip better.`}
            </p>
          )}
          <div className="flex items-start justify-between gap-2 pt-1 border-t border-white/[0.06]">
            <p className="text-[10px] text-slate-400 leading-relaxed min-w-0 break-words">
              <a href={track.license_url} target="_blank" rel="noreferrer" className="underline">
                {track.license}
              </a>{" "}
              · source: {track.source}. Credit required when you post: {track.credit}
            </p>
            <button
              onClick={copyCredit}
              data-testid="music-copy-credit"
              className="shrink-0 px-2 py-1 rounded-lg bg-white/[0.06] hover:bg-white/[0.12] border border-white/[0.08] text-[10px] font-semibold text-slate-300 flex items-center gap-1"
            >
              {copied ? <Check className="w-3 h-3 text-emerald-400" /> : <Copy className="w-3 h-3" />}
              {copied ? "Copied" : "Copy credit"}
            </button>
          </div>
        </div>
      )}

      <div className={`flex items-center gap-3 ${enabled ? "" : "opacity-40"}`}>
        <span className="text-[11px] text-slate-400 shrink-0">Music volume</span>
        <input
          type="range"
          min={0}
          max={100}
          step={5}
          value={Math.round(volume * 100)}
          disabled={!enabled}
          data-testid="music-volume"
          onChange={(e) => {
            const v = Number(e.target.value) / 100;
            setVolume(v);
            // Heard immediately in the preview; saved when the slider is released
            if (music) onMusicChange({ ...music, volume: v });
          }}
          onMouseUp={() => update({ volume })}
          onKeyUp={() => update({ volume })}
          onTouchEnd={() => update({ volume })}
          className="w-full h-1.5 bg-white/20 rounded-lg appearance-none cursor-pointer accent-purple-500"
        />
        <span className="text-[11px] font-mono text-slate-300 w-9 text-right">{Math.round(volume * 100)}%</span>
      </div>
      <p className="text-[10px] text-slate-500">
        The music is cut to the clip, fades in and out, and ducks under the speaker automatically.
      </p>
    </div>
  );
};
