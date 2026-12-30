"use client";

import React, { useEffect, useRef, useState } from "react";
import { Sparkles, Loader2, Copy, Check, AlertCircle } from "lucide-react";

interface SocialCaptionPanelProps {
  projectId: string;
  clipId: string;
  caption: string;
  /** Why automatic generation failed for this clip (empty when it worked). */
  generationError?: string;
  /** Called with the new caption after it is generated or edited. */
  onCaptionChange: (caption: string) => void;
}

/** AI post caption for one clip: Generate with Gemini, edit in the text area, copy. */
export const SocialCaptionPanel: React.FC<SocialCaptionPanelProps> = ({
  projectId,
  clipId,
  caption,
  generationError = "",
  onCaptionChange,
}) => {
  const [text, setText] = useState(caption);
  const [generating, setGenerating] = useState(false);
  const [error, setError] = useState<string | null>(
    !caption && generationError ? `Automatic caption failed: ${generationError}` : null
  );
  const [copied, setCopied] = useState(false);
  // What the backend currently holds, so only real edits are saved
  const saved = useRef(caption);
  const textArea = useRef<HTMLTextAreaElement>(null);

  // Another clip was opened: show that clip's caption
  useEffect(() => {
    setText(caption);
    saved.current = caption;
    setError(!caption && generationError ? `Automatic caption failed: ${generationError}` : null);
    setCopied(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [clipId]);

  const endpoint = `/api/projects/${projectId}/clips/${clipId}/social-caption`;

  const generate = async () => {
    setGenerating(true);
    setError(null);
    try {
      const res = await fetch(`${endpoint}/generate`, { method: "POST" });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || "Caption generation failed.");
      setText(data.caption);
      saved.current = data.caption;
      onCaptionChange(data.caption);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Caption generation failed.");
    } finally {
      setGenerating(false);
    }
  };

  // Edits are saved when the text area loses focus
  const saveEdit = async () => {
    if (text === saved.current) return;
    saved.current = text;
    onCaptionChange(text);
    try {
      await fetch(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ caption: text }),
      });
    } catch (err) {
      console.error("Failed to save caption", err);
    }
  };

  const copy = async () => {
    let ok = false;
    try {
      await navigator.clipboard.writeText(text);
      ok = true;
    } catch {
      // Clipboard API refused (permission / focus): copy the text area's selection instead
      const area = textArea.current;
      if (area) {
        area.select();
        ok = document.execCommand("copy");
        area.setSelectionRange(area.value.length, area.value.length);
      }
    }
    if (ok) {
      setError(null);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } else {
      setError("Could not copy to the clipboard. Select the text and copy it manually.");
    }
  };

  return (
    <div className="p-4 rounded-xl bg-white/[0.03] border border-white/[0.08] space-y-3">
      <div className="flex items-center justify-between gap-2">
        <label className="text-xs font-semibold uppercase tracking-wider text-gray-400 flex items-center gap-1.5">
          <Sparkles className="w-3.5 h-3.5 text-purple-400" />
          AI Post Caption
        </label>
        <button
          onClick={generate}
          disabled={generating}
          data-testid="generate-caption"
          className="px-3 py-1.5 rounded-lg glow-btn-purple text-[11px] font-bold uppercase tracking-wide flex items-center gap-1.5 disabled:opacity-60"
        >
          {generating ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Sparkles className="w-3.5 h-3.5" />}
          {generating ? "Generating..." : text ? "Regenerate Caption" : "Generate Caption"}
        </button>
      </div>

      {error && (
        <p className="text-[11px] text-red-300 flex items-start gap-1.5">
          <AlertCircle className="w-3.5 h-3.5 shrink-0 mt-0.5" />
          {error}
        </p>
      )}

      <textarea
        ref={textArea}
        value={text}
        onChange={(e) => setText(e.target.value)}
        onBlur={saveEdit}
        rows={10}
        data-testid="caption-text"
        placeholder="Click Generate Caption to write a caption from this clip's transcript and hook. You can edit it here before copying."
        className="w-full bg-black/40 border border-white/10 rounded-lg px-3 py-2 text-xs text-white leading-relaxed focus:outline-none focus:border-purple-500 resize-y"
      />

      <div className="flex items-center justify-between gap-2">
        <span className="text-[10px] text-slate-500">{text.length} karakter</span>
        <button
          onClick={copy}
          disabled={!text.trim()}
          data-testid="copy-caption"
          className="px-3 py-1.5 rounded-lg bg-white/[0.06] hover:bg-white/[0.12] border border-white/[0.08] text-[11px] font-semibold text-slate-200 flex items-center gap-1.5 disabled:opacity-40"
        >
          {copied ? <Check className="w-3.5 h-3.5 text-emerald-400" /> : <Copy className="w-3.5 h-3.5" />}
          {copied ? "Copied" : "Copy Caption"}
        </button>
      </div>
    </div>
  );
};
