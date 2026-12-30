"use client";

import React, { useState, useRef, useEffect, useMemo } from "react";
import { Play, Pause, RotateCcw, Volume2, VolumeX, Move, Sparkles, AlertCircle, Loader2 } from "lucide-react";

interface CaptionCard {
  id: string;
  start: number;
  end: number;
  text: string;
}

export interface CropKeyframe {
  time: number;
  x: number;
  y: number;
  width: number;
  height: number;
  focus_x?: number | null;
  focus_y?: number | null;
  aspect?: string;
  speaker?: number | null;
  cut?: boolean;
  manual_override?: boolean;
}

interface RemotionPreviewProps {
  videoSrc: string;
  startTime: number;
  endTime: number;
  aspectRatio: "9:16" | "1:1" | "16:9";
  cropKeyframes: CropKeyframe[];
  captions: CaptionCard[];
  captionPreset: "bold" | "clean" | "finance" | "podcast";
  /** Opening hook banner text (the Gemini hook), shown once at the start of the clip. */
  hookText?: string;
  /** Prepared background-music bed for this clip (starts at the clip start); empty = no music. */
  musicSrc?: string;
  /** Music gain 0..1, the same gain the export applies. */
  musicVolume?: number;
  /** User dragged the frame: lock the framing on this focus point (source pixels). */
  onManualReframe?: (focusX: number, focusY: number) => Promise<void> | void;
  /** Restore the AI active-speaker crop. */
  onResetToAI?: () => Promise<void> | void;
}

// --- Framing rules. These mirror core/cropping/cropper.py exactly (preview == export). ---
// Face centre sits 42% from the top of the crop (headroom above the head).
const HEADROOM = 0.42;

const keyframeFocus = (kf: CropKeyframe): [number, number] =>
  kf.focus_x != null && kf.focus_y != null
    ? [kf.focus_x, kf.focus_y]
    : [kf.x + kf.width / 2, kf.y + HEADROOM * kf.height];

const focusAt = (keyframes: CropKeyframe[], time: number): [number, number] => {
  if (time <= keyframes[0].time) return keyframeFocus(keyframes[0]);
  const lastKf = keyframes[keyframes.length - 1];
  if (time >= lastKf.time) return keyframeFocus(lastKf);
  let lo = 0;
  let hi = keyframes.length - 1;
  while (hi - lo > 1) {
    const mid = (lo + hi) >> 1;
    if (keyframes[mid].time <= time) lo = mid;
    else hi = mid;
  }
  const [x0, y0] = keyframeFocus(keyframes[lo]);
  const [x1, y1] = keyframeFocus(keyframes[hi]);
  const t0 = keyframes[lo].time;
  const t1 = keyframes[hi].time;
  // A cut keyframe is a step: hold the previous framing until the exact cut time
  if (keyframes[hi].cut || t1 <= t0) return [x0, y0];
  const a = (time - t0) / (t1 - t0);
  return [x0 + (x1 - x0) * a, y0 + (y1 - y0) * a];
};

const cropSize = (srcW: number, srcH: number, arW: number, arH: number): [number, number] =>
  srcW / srcH > arW / arH
    ? [Math.min(Math.round((srcH * arW) / arH), srcW), srcH]
    : [srcW, Math.min(Math.round((srcW * arH) / arW), srcH)];

const clamp = (val: number, min: number, max: number) => Math.max(min, Math.min(val, max));

export const RemotionPreview: React.FC<RemotionPreviewProps> = ({
  videoSrc,
  startTime,
  endTime,
  aspectRatio = "9:16",
  cropKeyframes,
  captions,
  captionPreset = "clean",
  hookText = "",
  musicSrc = "",
  musicVolume = 0.5,
  onManualReframe,
  onResetToAI
}) => {
  const videoRef = useRef<HTMLVideoElement>(null);
  const musicRef = useRef<HTMLAudioElement>(null);
  const containerRef = useRef<HTMLDivElement>(null);
  const [isPlaying, setIsPlaying] = useState(false);
  const [currentTime, setCurrentTime] = useState(startTime);
  const [isMuted, setIsMuted] = useState(false);
  // While dragging: the crop's top-left corner in SOURCE pixels (saved on mouse-up)
  const [dragCrop, setDragCrop] = useState<{ x: number; y: number } | null>(null);
  const dragStart = useRef<{ x: number; y: number } | null>(null);
  const [savingCrop, setSavingCrop] = useState(false);
  const [videoDims, setVideoDims] = useState<{ w: number; h: number } | null>(null);
  const [boxWidth, setBoxWidth] = useState(0);
  const [videoError, setVideoError] = useState<string | null>(null);
  const [captionLayout, setCaptionLayout] = useState<{ top: number; height: number } | null>(null);
  const [hookLayout, setHookLayout] = useState<{
    top: number; height: number; in: number; out: number; out_start: number; duration: number; slide: number;
  } | null>(null);

  useEffect(() => {
    setDragCrop(null);
    setIsPlaying(false);
    if (videoRef.current) {
      videoRef.current.pause();
      videoRef.current.currentTime = startTime;
      setCurrentTime(startTime);
    }
  }, [startTime, videoSrc]);

  useEffect(() => {
    setVideoError(null);
    setVideoDims(null);
  }, [videoSrc]);

  // Track the preview box width so the crop can be scaled exactly
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const update = () => setBoxWidth(el.clientWidth);
    update();
    const observer = new ResizeObserver(update);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  // Caption strip position comes from the backend renderer (same numbers the export uses)
  useEffect(() => {
    let cancelled = false;
    fetch(`/api/captions/layout?aspect=${encodeURIComponent(aspectRatio)}`)
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (!cancelled && data) setCaptionLayout({ top: data.top, height: data.height });
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [aspectRatio]);

  const [ctaLayout, setCtaLayout] = useState<{ top: number; height: number; fade: number } | null>(null);
  useEffect(() => {
    let cancelled = false;
    fetch(`/api/cta/layout?aspect=${encodeURIComponent(aspectRatio)}`)
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (!cancelled && data) setCtaLayout(data);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [aspectRatio]);

  // Hook banner position and animation timing also come from the backend (same numbers as the export)
  useEffect(() => {
    let cancelled = false;
    fetch(`/api/hook/layout?aspect=${encodeURIComponent(aspectRatio)}`)
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (!cancelled && data) setHookLayout(data);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [aspectRatio]);

  const handleTimeUpdate = () => {
    if (!videoRef.current) return;
    const curr = videoRef.current.currentTime;
    if (curr >= endTime) {
      videoRef.current.currentTime = startTime;
      setCurrentTime(startTime);
    } else {
      setCurrentTime(curr);
    }
  };

  // Background music follows the video: same position (relative to the clip start), same
  // play/pause state, and the same gain the export uses.
  const syncMusic = () => {
    const v = videoRef.current;
    const a = musicRef.current;
    if (!v || !a || !musicSrc) return;
    const target = clamp(v.currentTime - startTime, 0, Math.max(0, endTime - startTime));
    if (Math.abs(a.currentTime - target) > 0.12) a.currentTime = target;
    if (v.paused && !a.paused) a.pause();
    if (!v.paused && a.paused) a.play().catch(() => {});
  };

  useEffect(() => {
    if (musicRef.current) musicRef.current.volume = clamp(musicVolume, 0, 1);
  }, [musicVolume, musicSrc]);

  useEffect(() => {
    syncMusic();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [musicSrc, isPlaying]);

  // timeupdate only fires ~4x/s; follow the playhead every frame so crop and captions stay in sync
  useEffect(() => {
    if (!isPlaying) return;
    let raf = requestAnimationFrame(function tick() {
      handleTimeUpdate();
      syncMusic();
      raf = requestAnimationFrame(tick);
    });
    return () => cancelAnimationFrame(raf);
  }, [isPlaying, startTime, endTime]);

  const handleLoadedMetadata = () => {
    const v = videoRef.current;
    if (!v) return;
    setVideoDims({ w: v.videoWidth, h: v.videoHeight });
    if (v.currentTime < startTime || v.currentTime > endTime) {
      v.currentTime = startTime;
    }
  };

  const togglePlay = () => {
    const v = videoRef.current;
    if (!v) return;
    if (v.paused) {
      v.play().catch((err) => {
        setVideoError(`Playback failed: ${err?.message || "unknown error"}`);
      });
    } else {
      v.pause();
    }
  };

  const handleSeek = (e: React.ChangeEvent<HTMLInputElement>) => {
    const val = parseFloat(e.target.value);
    if (videoRef.current) {
      videoRef.current.currentTime = val;
      setCurrentTime(val);
      syncMusic();
    }
  };

  // Aspect ratio dimensions in preview box
  const aspectClass =
    aspectRatio === "9:16" ? "aspect-[9/16] w-[290px] sm:w-[320px]" :
    aspectRatio === "1:1" ? "aspect-square w-[320px] sm:w-[380px]" :
    "aspect-video w-[420px] sm:w-[520px]";

  // Crop window in source pixels at the current time: same keyframes, same maths as the export
  const srcW = videoDims?.w || 1920;
  const srcH = videoDims?.h || 1080;
  const [arW, arH] = aspectRatio === "9:16" ? [9, 16] : aspectRatio === "1:1" ? [1, 1] : [16, 9];
  const [cropW, cropH] = cropSize(srcW, srcH, arW, arH);

  const sortedKeyframes = useMemo(
    () => [...cropKeyframes].sort((a, b) => a.time - b.time),
    [cropKeyframes]
  );
  const isManual = sortedKeyframes.some((kf) => kf.manual_override);

  const [focusX, focusY] =
    sortedKeyframes.length > 0
      ? focusAt(sortedKeyframes, currentTime)
      : [srcW / 2, (srcH - cropH) / 2 + HEADROOM * cropH];
  const aiCropX = Math.round(clamp(focusX - cropW / 2, 0, srcW - cropW));
  const aiCropY = Math.round(clamp(focusY - HEADROOM * cropH, 0, srcH - cropH));
  const effectiveCropX = dragCrop ? dragCrop.x : aiCropX;
  const effectiveCropY = dragCrop ? dragCrop.y : aiCropY;
  // Preview pixels per source pixel
  const scale = boxWidth > 0 ? boxWidth / cropW : 0;

  // Active caption: the latest card that has started, until it ends or the next one starts
  const sortedCaptions = useMemo(
    () => [...captions].filter((c) => c.text?.trim()).sort((a, b) => a.start - b.start),
    [captions]
  );
  // Opening hook: slides + fades in at the clip start and out again; mirrors the FFmpeg export
  // expressions in core/rendering/ffmpeg_exporter.py. Captions stay hidden until it is gone.
  const hook = hookText.trim();
  const clipTime = currentTime - startTime;
  const hookActive = !!hook && !!hookLayout && clipTime < hookLayout.duration;
  let hookOpacity = 0;
  let hookShift = 0;
  if (hookActive && hookLayout) {
    const enter = clamp(clipTime / hookLayout.in, 0, 1);
    const leave = clamp((clipTime - hookLayout.out_start) / hookLayout.out, 0, 1);
    hookOpacity = Math.min(enter, 1 - leave);
    hookShift = -hookLayout.slide * ((1 - enter) ** 2 + leave ** 2);
  }

  // Lower-third CTA: fades in the moment the hook is gone, then stays until the clip ends
  const ctaStart = hook && hookLayout ? hookLayout.duration : 0;
  const ctaOpacity =
    ctaLayout && (!hook || hookLayout) ? clamp((clipTime - ctaStart) / ctaLayout.fade, 0, 1) : 0;

  let activeCaptionId: string | null = null;
  for (let i = 0; i < sortedCaptions.length && !hookActive; i++) {
    const card = sortedCaptions[i];
    if (card.start > currentTime) break;
    const visibleUntil = Math.min(card.end, sortedCaptions[i + 1]?.start ?? card.end);
    if (currentTime < visibleUntil) activeCaptionId = card.id;
  }

  // Manual drag: move the crop window; on release the position is saved as a locked framing
  const handleMouseDown = (e: React.MouseEvent) => {
    if (!onManualReframe || scale <= 0 || savingCrop) return;
    dragStart.current = { x: e.clientX, y: e.clientY };
    setDragCrop({ x: effectiveCropX, y: effectiveCropY });
  };

  const handleMouseMove = (e: React.MouseEvent) => {
    if (!dragStart.current || !dragCrop || scale <= 0) return;
    // Dragging the picture right reveals what is further left in the source
    const dx = (e.clientX - dragStart.current.x) / scale;
    const dy = (e.clientY - dragStart.current.y) / scale;
    dragStart.current = { x: e.clientX, y: e.clientY };
    setDragCrop({
      x: clamp(dragCrop.x - dx, 0, srcW - cropW),
      y: clamp(dragCrop.y - dy, 0, srcH - cropH)
    });
  };

  const handleMouseUp = async () => {
    if (!dragStart.current || !dragCrop) return;
    dragStart.current = null;
    const moved = Math.abs(dragCrop.x - aiCropX) > 1 || Math.abs(dragCrop.y - aiCropY) > 1;
    if (!moved || !onManualReframe) {
      setDragCrop(null);
      return;
    }
    setSavingCrop(true);
    try {
      // Convert the crop corner back to the focus point the backend stores
      await onManualReframe(dragCrop.x + cropW / 2, dragCrop.y + HEADROOM * cropH);
    } finally {
      setSavingCrop(false);
      setDragCrop(null);
    }
  };

  const resetToAI = async () => {
    if (!onResetToAI) return;
    setSavingCrop(true);
    try {
      await onResetToAI();
    } finally {
      setSavingCrop(false);
      setDragCrop(null);
    }
  };

  // Full export resolution: the preview shows the exact pixels the export burns in
  const captionSrc = (text: string) =>
    `/api/captions/render?text=${encodeURIComponent(text)}&preset=${captionPreset}&aspect=${encodeURIComponent(aspectRatio)}&scale=1`;

  return (
    <div className="flex flex-col items-center select-none" onMouseUp={handleMouseUp} onMouseLeave={handleMouseUp}>
      {/* Video Framing Box */}
      <div
        ref={containerRef}
        onMouseDown={handleMouseDown}
        onMouseMove={handleMouseMove}
        data-crop-x={effectiveCropX}
        data-crop-y={effectiveCropY}
        data-crop-mode={isManual ? "manual" : "ai"}
        className={`relative overflow-hidden rounded-2xl bg-black shadow-2xl border-2 cursor-grab ${
          isManual || dragCrop ? "border-amber-500/80" : "border-purple-500/40"
        } ${aspectClass}`}
      >
        {/* Render underlying video stream */}
        <video
          ref={videoRef}
          src={videoSrc}
          onTimeUpdate={handleTimeUpdate}
          onLoadedMetadata={handleLoadedMetadata}
          onPlay={() => setIsPlaying(true)}
          onPause={() => setIsPlaying(false)}
          onError={() =>
            setVideoError(
              "This video cannot be played in this browser (unsupported codec or missing file). Try Chrome, or re-import the video."
            )
          }
          muted={isMuted}
          playsInline
          preload="metadata"
          className="absolute top-0 left-0 max-w-none pointer-events-none"
          style={{
            width: `${srcW * scale}px`,
            height: `${srcH * scale}px`,
            transform: `translate(${-effectiveCropX * scale}px, ${-effectiveCropY * scale}px)`,
          }}
        />

        {musicSrc && (
          <audio
            ref={musicRef}
            src={musicSrc}
            preload="auto"
            muted={isMuted}
            data-testid="preview-music"
            onLoadedMetadata={syncMusic}
          />
        )}

        {/* Live captions: the very same PNG strips the export burns in, at the same position */}
        {captionLayout && (
          <div
            className="absolute left-0 right-0 pointer-events-none z-20"
            style={{ top: `${captionLayout.top * 100}%`, height: `${captionLayout.height * 100}%` }}
          >
            {sortedCaptions.map((card) => (
              // eslint-disable-next-line @next/next/no-img-element
              <img
                key={`${card.id}-${card.text}`}
                src={captionSrc(card.text)}
                alt=""
                draggable={false}
                data-caption-id={card.id}
                data-caption-text={card.text}
                data-active={activeCaptionId === card.id ? "1" : "0"}
                className="absolute inset-0 w-full h-full"
                style={{ opacity: activeCaptionId === card.id ? 1 : 0 }}
              />
            ))}
          </div>
        )}

        {hook && hookLayout && (
          <div
            className="absolute left-0 right-0 pointer-events-none z-20"
            style={{ top: `${hookLayout.top * 100}%`, height: `${hookLayout.height * 100}%` }}
          >
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img
              src={`/api/hook/render?text=${encodeURIComponent(hook)}&aspect=${encodeURIComponent(aspectRatio)}`}
              alt=""
              draggable={false}
              data-hook-active={hookActive ? "1" : "0"}
              className="absolute inset-0 w-full h-full"
              style={{ opacity: hookOpacity, transform: `translateX(${hookShift * 100}%)` }}
            />
          </div>
        )}

        {ctaLayout && (
          <div
            className="absolute left-0 right-0 pointer-events-none z-20"
            style={{ top: `${ctaLayout.top * 100}%`, height: `${ctaLayout.height * 100}%` }}
          >
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img
              src={`/api/cta/render?aspect=${encodeURIComponent(aspectRatio)}`}
              alt=""
              draggable={false}
              data-cta-opacity={ctaOpacity}
              className="absolute inset-0 w-full h-full"
              style={{ opacity: ctaOpacity }}
            />
          </div>
        )}

        {videoError && (
          <div className="absolute inset-0 z-30 flex flex-col items-center justify-center gap-2 bg-black/85 p-4 text-center">
            <AlertCircle className="w-6 h-6 text-red-400" />
            <p className="text-xs text-red-200 leading-relaxed">{videoError}</p>
          </div>
        )}

        {/* Reframe status banner */}
        <div className="absolute top-3 left-3 right-3 flex items-center justify-between pointer-events-none z-20">
          <span className="text-[10px] font-semibold tracking-wider uppercase px-2 py-0.5 rounded-full bg-black/60 backdrop-blur-md border border-white/10 text-gray-300 flex items-center gap-1">
            <span className="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse" />
            {aspectRatio} Preview
          </span>
          {isManual || dragCrop ? (
            <span className="text-[10px] font-bold tracking-wider uppercase px-2 py-0.5 rounded-full bg-amber-500/30 border border-amber-500 text-amber-300">
              Manual Reframe
            </span>
          ) : (
            <span className="text-[10px] font-bold tracking-wider uppercase px-2 py-0.5 rounded-full bg-purple-500/30 border border-purple-500/60 text-purple-200">
              AI Speaker Crop
            </span>
          )}
        </div>
      </div>

      {/* Control Bar */}
      <div className="w-full max-w-md mt-4 p-3 rounded-xl glass-panel flex flex-col gap-2.5">
        <div className="flex items-center gap-3">
          <input
            type="range"
            min={startTime}
            max={endTime}
            step={0.05}
            value={currentTime}
            onChange={handleSeek}
            className="w-full h-1.5 bg-white/20 rounded-lg appearance-none cursor-pointer accent-purple-500"
          />
        </div>

        <div className="flex items-center justify-between text-xs text-gray-300 px-1">
          <div className="flex items-center gap-2">
            <button
              onClick={togglePlay}
              className="p-2 rounded-lg bg-white/10 hover:bg-white/20 text-white transition"
            >
              {isPlaying ? <Pause className="w-4 h-4" /> : <Play className="w-4 h-4 fill-white" />}
            </button>
            <button
              onClick={() => {
                if (videoRef.current) videoRef.current.currentTime = startTime;
                setCurrentTime(startTime);
              }}
              className="p-2 rounded-lg bg-white/5 hover:bg-white/15 text-gray-400 hover:text-white transition"
            >
              <RotateCcw className="w-4 h-4" />
            </button>
            <button
              onClick={() => setIsMuted(!isMuted)}
              className="p-2 rounded-lg bg-white/5 hover:bg-white/15 text-gray-400 hover:text-white transition"
            >
              {isMuted ? <VolumeX className="w-4 h-4 text-red-400" /> : <Volume2 className="w-4 h-4" />}
            </button>
            <span className="font-mono text-[11px] text-gray-400">
              {(currentTime - startTime).toFixed(1)}s / {(endTime - startTime).toFixed(1)}s
            </span>
          </div>

          {/* Reset to AI Button */}
          {isManual ? (
            <button
              onClick={resetToAI}
              disabled={savingCrop}
              className="px-2.5 py-1 rounded-lg bg-amber-500/20 hover:bg-amber-500/30 text-amber-300 text-[11px] font-semibold border border-amber-500/40 flex items-center gap-1 transition disabled:opacity-50"
            >
              {savingCrop ? <Loader2 className="w-3 h-3 animate-spin" /> : <Sparkles className="w-3 h-3" />}
              Reset to AI
            </button>
          ) : (
            <span className="text-[11px] text-gray-500 flex items-center gap-1">
              <Move className="w-3 h-3" /> Drag frame to adjust
            </span>
          )}
        </div>
      </div>
    </div>
  );
};
