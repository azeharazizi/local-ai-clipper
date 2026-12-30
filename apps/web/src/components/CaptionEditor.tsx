"use client";

import React from "react";
import { Plus, Trash2, Split, Combine, Type, Sliders } from "lucide-react";

export interface CaptionCard {
  id: string;
  start: number;
  end: number;
  text: string;
}

interface CaptionEditorProps {
  captions: CaptionCard[];
  activePreset: "bold" | "clean" | "finance" | "podcast";
  onPresetChange: (preset: "bold" | "clean" | "finance" | "podcast") => void;
  onCaptionsChange: (updated: CaptionCard[]) => void;
}

export const CaptionEditor: React.FC<CaptionEditorProps> = ({
  captions,
  activePreset,
  onPresetChange,
  onCaptionsChange,
}) => {
  const handleTextChange = (id: string, newText: string) => {
    onCaptionsChange(captions.map(c => c.id === id ? { ...c, text: newText } : c));
  };

  const handleTimingChange = (id: string, field: "start" | "end", val: number) => {
    onCaptionsChange(captions.map(c => c.id === id ? { ...c, [field]: Math.max(0, val) } : c));
  };

  const handleDelete = (id: string) => {
    onCaptionsChange(captions.filter(c => c.id !== id));
  };

  const handleSplit = (index: number) => {
    const target = captions[index];
    const words = target.text.split(" ");
    if (words.length <= 1) return;

    const mid = Math.ceil(words.length / 2);
    const midTime = target.start + (target.end - target.start) / 2;

    const card1: CaptionCard = {
      id: `${target.id}-1`,
      start: round(target.start),
      end: round(midTime),
      text: words.slice(0, mid).join(" ")
    };
    const card2: CaptionCard = {
      id: `${target.id}-2`,
      start: round(midTime),
      end: round(target.end),
      text: words.slice(mid).join(" ")
    };

    const updated = [...captions];
    updated.splice(index, 1, card1, card2);
    onCaptionsChange(updated);
  };

  const handleMerge = (index: number) => {
    if (index >= captions.length - 1) return;
    const current = captions[index];
    const next = captions[index + 1];

    const merged: CaptionCard = {
      id: current.id,
      start: current.start,
      end: next.end,
      text: `${current.text} ${next.text}`
    };

    const updated = [...captions];
    updated.splice(index, 2, merged);
    onCaptionsChange(updated);
  };

  const round = (num: number) => Math.round(num * 100) / 100;

  return (
    <div className="flex flex-col gap-4">
      {/* Preset Selector */}
      <div className="flex flex-col gap-2">
        <label className="text-xs font-semibold uppercase tracking-wider text-gray-400 flex items-center gap-1.5">
          <Sliders className="w-3.5 h-3.5 text-purple-400" />
          Caption Style Preset
        </label>
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
          {(["bold", "clean", "finance", "podcast"] as const).map((preset) => (
            <button
              key={preset}
              onClick={() => onPresetChange(preset)}
              className={`py-2 px-3 rounded-xl text-xs font-bold uppercase tracking-wide transition border ${
                activePreset === preset
                  ? "bg-purple-600/30 border-purple-500 text-purple-200 shadow-[0_0_15px_rgba(139,92,246,0.3)]"
                  : "bg-white/5 border-white/10 text-gray-400 hover:text-white hover:bg-white/10"
              }`}
            >
              {preset === "bold" ? "🔥 Bold" :
               preset === "finance" ? "💰 Finance Accent" :
               preset === "clean" ? "✨ Clean (Default)" : "🎙️ Podcast"}
            </button>
          ))}
        </div>
      </div>

      {/* Subtitle Cards List */}
      <div className="flex flex-col gap-2.5 max-h-[420px] overflow-y-auto pr-1">
        <label className="text-xs font-semibold uppercase tracking-wider text-gray-400 flex items-center gap-1.5">
          <Type className="w-3.5 h-3.5 text-purple-400" />
          Synchronized Word Subtitles ({captions.length} cards)
        </label>

        {captions.length === 0 ? (
          <div className="p-6 text-center text-xs text-gray-500 border border-dashed border-white/10 rounded-xl">
            No subtitles generated for this range.
          </div>
        ) : (
          captions.map((card, idx) => (
            <div
              key={card.id}
              className="p-3 rounded-xl bg-white/5 border border-white/10 hover:border-white/20 transition flex flex-col gap-2"
            >
              <div className="flex items-center justify-between gap-2">
                <input
                  type="text"
                  value={card.text}
                  onChange={(e) => handleTextChange(card.id, e.target.value)}
                  className="w-full bg-black/40 border border-white/10 rounded-lg px-2.5 py-1.5 text-xs text-white focus:outline-none focus:border-purple-500 font-medium"
                />
                <button
                  onClick={() => handleDelete(card.id)}
                  title="Delete card"
                  className="p-1.5 rounded-lg text-gray-400 hover:text-red-400 hover:bg-red-500/10 transition shrink-0"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                </button>
              </div>

              <div className="flex items-center justify-between text-[11px] text-gray-400">
                <div className="flex items-center gap-2">
                  <span>Start:</span>
                  <input
                    type="number"
                    step="0.1"
                    value={card.start}
                    onChange={(e) => handleTimingChange(card.id, "start", parseFloat(e.target.value))}
                    className="w-14 bg-black/30 border border-white/10 rounded px-1.5 py-0.5 text-center text-white"
                  />
                  <span>End:</span>
                  <input
                    type="number"
                    step="0.1"
                    value={card.end}
                    onChange={(e) => handleTimingChange(card.id, "end", parseFloat(e.target.value))}
                    className="w-14 bg-black/30 border border-white/10 rounded px-1.5 py-0.5 text-center text-white"
                  />
                </div>

                <div className="flex items-center gap-1">
                  <button
                    onClick={() => handleSplit(idx)}
                    title="Split into two cards"
                    className="p-1 rounded bg-white/5 hover:bg-white/10 text-gray-300 hover:text-white transition flex items-center gap-1 text-[10px]"
                  >
                    <Split className="w-3 h-3" /> Split
                  </button>
                  {idx < captions.length - 1 && (
                    <button
                      onClick={() => handleMerge(idx)}
                      title="Merge with next card"
                      className="p-1 rounded bg-white/5 hover:bg-white/10 text-gray-300 hover:text-white transition flex items-center gap-1 text-[10px]"
                    >
                      <Combine className="w-3 h-3" /> Merge
                    </button>
                  )}
                </div>
              </div>
            </div>
          ))
        )}
      </div>
    </div>
  );
};
