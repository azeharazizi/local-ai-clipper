"use client";

import React, { useState, useEffect, useRef } from "react";
import {
  Flame,
  Upload,
  Video,
  Settings as SettingsIcon,
  Sparkles,
  Play,
  Film,
  Download,
  CheckCircle,
  AlertCircle,
  Loader2,
  Clock,
  Layers,
  Sliders,
  Share2,
  Zap,
  ArrowRight,
  RefreshCw,
  Edit3,
  ExternalLink,
  MoreVertical,
  Trash2,
  X
} from "lucide-react";
import Link from "next/link";
import { SettingsModal } from "@/components/SettingsModal";
import { RemotionPreview } from "@/components/RemotionPreview";
import { CaptionEditor, CaptionCard } from "@/components/CaptionEditor";
import { SocialCaptionPanel } from "@/components/SocialCaptionPanel";
import { MusicPanel, MusicState } from "@/components/MusicPanel";

// Video uploads bypass the Next.js proxy (see processUploadedFile) and post to the API directly
const UPLOAD_API_URL = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

interface ProjectItem {
  id: string;
  title: string;
  source_type: string;
  status: string;
  stage: string;
  progress: number;
  duration: number;
  clip_count: number;
  created_at: string;
}

interface ClipCandidate {
  id: string;
  start: number;
  end: number;
  duration: number;
  category: string;
  hook: string;
  opening_sentence: string;
  closing_sentence: string;
  viral_score: number;
  score_breakdown: any;
  reason: string;
  comment_potential: string;
  must_post_first: boolean;
  text_overlay?: string;
  short_caption?: string;
  social_caption?: string;
  social_caption_error?: string;
  music?: MusicState;
  crop_keyframes: any[];
  captions: CaptionCard[];
  export?: { url: string; aspect_ratio?: string; resolution?: string } | null;
}

interface ExportResult {
  url?: string;
  error?: string;
  /** The export worked, but something was left out (e.g. music could not be added). */
  warning?: string;
}

export default function Home() {
  const [youtubeUrl, setYoutubeUrl] = useState("");
  const [uploading, setUploading] = useState(false);
  const [uploadProgress, setUploadProgress] = useState<number | null>(null);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [isDraggingFile, setIsDraggingFile] = useState(false);
  const [isSettingsOpen, setIsSettingsOpen] = useState(false);
  const [projects, setProjects] = useState<ProjectItem[]>([]);
  const [activeProjectId, setActiveProjectId] = useState<string | null>(null);
  const [projectDetails, setProjectDetails] = useState<any | null>(null);
  const [selectedClip, setSelectedClip] = useState<ClipCandidate | null>(null);
  const [isEditorOpen, setIsEditorOpen] = useState(false);

  // Timer for processing elapsed time
  const [elapsedSeconds, setElapsedSeconds] = useState(0);

  // Editor states
  const [aspectRatio, setAspectRatio] = useState<"9:16" | "1:1" | "16:9">("9:16");
  const [captionPreset, setCaptionPreset] = useState<"bold" | "clean" | "finance" | "podcast">("clean");
  const [captions, setCaptions] = useState<CaptionCard[]>([]);
  const [music, setMusic] = useState<MusicState | null>(null);
  const [cropKeyframes, setCropKeyframes] = useState<any[]>([]);

  // Export states
  const [exporting, setExporting] = useState(false);
  // Export result per clip, so switching clips or background refreshes never lose a download link
  const [exportResults, setExportResults] = useState<Record<string, ExportResult>>({});
  const [exportingClipId, setExportingClipId] = useState<string | null>(null);
  const [copiedField, setCopiedField] = useState<string | null>(null);

  // Delete project: card menu -> confirmation dialog -> DELETE /api/projects/{id}
  const [menuProjectId, setMenuProjectId] = useState<string | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<ProjectItem | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);

  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [retrying, setRetrying] = useState(false);

  const fileInputRef = useRef<HTMLInputElement>(null);
  const importSectionRef = useRef<HTMLDivElement>(null);
  // Refs mirror the current selection so interval/SSE callbacks never act on stale state
  const activeProjectIdRef = useRef<string | null>(null);
  // The newest project is opened automatically once, on first load only
  const autoOpenedRef = useRef(false);
  const selectedClipIdRef = useRef<string | null>(null);

  // Fetch projects list
  const fetchProjects = async () => {
    try {
      const res = await fetch("/api/projects");
      if (res.ok) {
        const data = await res.json();
        setProjects(data);
        // Auto-open the newest project on first load only (not again after the user deletes/closes one)
        if (!autoOpenedRef.current) {
          autoOpenedRef.current = true;
          if (!activeProjectIdRef.current && data.length > 0) {
            loadProject(data[0].id);
          }
        }
      }
    } catch (err) {
      console.error("Failed to load projects", err);
    }
  };

  useEffect(() => {
    fetchProjects();
    const interval = setInterval(fetchProjects, 10000);
    return () => clearInterval(interval);
  }, []);

  // Elapsed timer when processing
  useEffect(() => {
    let timer: any = null;
    if (projectDetails?.status === "processing") {
      timer = setInterval(() => {
        setElapsedSeconds((prev) => prev + 1);
      }, 1000);
    } else {
      setElapsedSeconds(0);
    }
    return () => {
      if (timer) clearInterval(timer);
    };
  }, [projectDetails?.status]);

  // Load project details.
  // keepSelection = background refresh (polling/SSE): never reset the clip the user is working on.
  const loadProject = async (projId: string, keepSelection = false) => {
    if (activeProjectIdRef.current !== projId) {
      setStatusMessage(null);
    }
    activeProjectIdRef.current = projId;
    setActiveProjectId(projId);
    try {
      const res = await fetch(`/api/projects/${projId}`);
      if (!res.ok) return;
      const data = await res.json();
      if (activeProjectIdRef.current !== projId) return;
      setProjectDetails(data);

      const clips: ClipCandidate[] = data.clips || [];
      // Exports already on disk (e.g. after a page reload) keep their download link
      setExportResults((prev) => {
        const next = { ...prev };
        for (const c of clips) {
          if (c.export?.url && !next[c.id]?.url) next[c.id] = { url: c.export.url };
        }
        return next;
      });
      const stillSelected = clips.some((c) => c.id === selectedClipIdRef.current);
      if (keepSelection && stillSelected) return;

      if (clips.length > 0) {
        const top = clips.find((c) => c.must_post_first) || clips[0];
        selectClip(top);
      } else {
        selectedClipIdRef.current = null;
        setSelectedClip(null);
        setCaptions([]);
        setCropKeyframes([]);
        setIsEditorOpen(false);
      }
    } catch (err) {
      console.error("Failed to load project details", err);
    }
  };

  // Select clip candidate
  const selectClip = (clip: ClipCandidate, openEditor = false) => {
    selectedClipIdRef.current = clip.id;
    setSelectedClip(clip);
    setCaptions(clip.captions || []);
    setCropKeyframes(clip.crop_keyframes || []);
    setMusic(clip.music || null);
    if (openEditor) {
      setIsEditorOpen(true);
    }
  };

  // Polling fallback while a project is processing (SSE can be buffered by the dev proxy)
  useEffect(() => {
    if (!activeProjectId || projectDetails?.status !== "processing") return;
    const interval = setInterval(() => loadProject(activeProjectId, true), 3000);
    return () => clearInterval(interval);
  }, [activeProjectId, projectDetails?.status]);

  // Keep the recent projects list in sync when the active project changes state
  useEffect(() => {
    if (projectDetails?.status) fetchProjects();
  }, [projectDetails?.status]);

  // SSE event listener for real-time progress updates
  useEffect(() => {
    if (!activeProjectId) return;

    const eventSource = new EventSource(`/api/projects/${activeProjectId}/events`);
    eventSource.onmessage = (event) => {
      try {
        const payload = JSON.parse(event.data);
        // Export events are reported by the export request itself
        if (["Rendering", "Exporting", "Export Error"].includes(payload.stage)) return;

        setStatusMessage(payload.message || null);
        setProjectDetails((prev: any) => {
          if (!prev || prev.id !== activeProjectId) return prev;
          return {
            ...prev,
            stage: payload.stage,
            progress: payload.progress
          };
        });

        // Terminal states: reload from the server to get the clips or the error message
        if (["Ready", "Error", "Cancelled"].includes(payload.stage)) {
          fetchProjects();
          loadProject(activeProjectId, true);
        }
      } catch (err) {
        console.error("Error parsing SSE event", err);
      }
    };

    return () => {
      eventSource.close();
    };
  }, [activeProjectId]);

  // YouTube import handler
  const handleYoutubeSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!youtubeUrl.trim()) return;

    setUploading(true);
    try {
      const res = await fetch("/api/projects/import-youtube", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url: youtubeUrl })
      });
      const data = await res.json();
      if (res.ok) {
        setYoutubeUrl("");
        await fetchProjects();
        loadProject(data.project_id);
      } else {
        alert(data.detail || "Failed to import YouTube video.");
      }
    } catch (err) {
      alert("Network error submitting YouTube URL.");
    } finally {
      setUploading(false);
    }
  };

  // File upload handler. The file goes straight to the local API, not through the Next.js
  // dev proxy: the proxy buffers request bodies and cuts them off at 10MB, which breaks real videos.
  const processUploadedFile = (file: File) => {
    setUploadError(null);
    const ext = file.name.includes(".") ? file.name.split(".").pop()!.toLowerCase() : "";
    if (!["mp4", "mov", "mkv", "webm"].includes(ext)) {
      setUploadError(`"${file.name}" is not supported. Please upload an MP4, MOV, MKV or WebM video.`);
      return;
    }
    if (file.size > 2 * 1024 * 1024 * 1024) {
      setUploadError(`"${file.name}" is larger than the 2GB limit.`);
      return;
    }

    setUploading(true);
    setUploadProgress(0);
    const formData = new FormData();
    formData.append("file", file);

    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${UPLOAD_API_URL}/api/projects/upload-video`);
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) setUploadProgress(Math.round((e.loaded / e.total) * 100));
    };
    const finish = () => {
      setUploading(false);
      setUploadProgress(null);
      if (fileInputRef.current) fileInputRef.current.value = "";
    };
    xhr.onload = async () => {
      let data: any = {};
      try {
        data = JSON.parse(xhr.responseText);
      } catch {}
      finish();
      if (xhr.status >= 200 && xhr.status < 300 && data.project_id) {
        await fetchProjects();
        loadProject(data.project_id);
      } else {
        setUploadError(data.detail || `Upload failed (HTTP ${xhr.status}). Check that the backend is running.`);
      }
    };
    xhr.onerror = () => {
      finish();
      setUploadError(`Could not reach the local API at ${UPLOAD_API_URL}. Make sure the backend is running, then try again.`);
    };
    xhr.send(formData);
  };

  const handleFileInputChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (file) processUploadedFile(file);
  };

  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault();
    setIsDraggingFile(false);
    const file = e.dataTransfer.files?.[0];
    if (file) processUploadedFile(file);
  };

  // Keep the cached project in sync with edits, so re-opening a clip shows its latest state
  const patchClip = (clipId: string, patch: Partial<ClipCandidate>) => {
    setProjectDetails((prev: any) =>
      prev ? { ...prev, clips: (prev.clips || []).map((c: ClipCandidate) => (c.id === clipId ? { ...c, ...patch } : c)) } : prev
    );
  };

  // Manual reframe: the user's framing is locked for the clip and always wins over the AI crop
  const handleManualReframe = async (focusX: number, focusY: number) => {
    if (!activeProjectId || !selectedClip) return;
    try {
      const res = await fetch(`/api/projects/${activeProjectId}/clips/${selectedClip.id}/reframe`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ focus_x: focusX, focus_y: focusY })
      });
      const data = await res.json().catch(() => null);
      if (res.ok && data?.keyframes) {
        setCropKeyframes(data.keyframes);
        patchClip(selectedClip.id, { crop_keyframes: data.keyframes });
      } else {
        alert(data?.detail || "Failed to save the manual framing.");
      }
    } catch (err) {
      alert("Network error saving the manual framing.");
    }
  };

  // Reset to AI: restore the active-speaker crop path
  const handleResetCrop = async () => {
    if (!activeProjectId || !selectedClip) return;
    try {
      const res = await fetch(`/api/projects/${activeProjectId}/clips/${selectedClip.id}/reframe/reset`, {
        method: "POST"
      });
      const data = await res.json().catch(() => null);
      if (res.ok && data?.keyframes) {
        setCropKeyframes(data.keyframes);
        patchClip(selectedClip.id, { crop_keyframes: data.keyframes });
      } else {
        alert(data?.detail || "Failed to restore the AI crop.");
      }
    } catch (err) {
      alert("Network error restoring the AI crop.");
    }
  };

  // Close the card menu when clicking anywhere else
  useEffect(() => {
    if (!menuProjectId) return;
    const close = () => setMenuProjectId(null);
    window.addEventListener("click", close);
    return () => window.removeEventListener("click", close);
  }, [menuProjectId]);

  const closeDeleteDialog = () => {
    if (deleting) return;
    setDeleteTarget(null);
    setDeleteError(null);
  };

  // Permanently delete a project. Only the project id is sent; the backend decides which files go.
  const confirmDeleteProject = async () => {
    if (!deleteTarget || deleting) return;
    const target = deleteTarget;
    setDeleting(true);
    setDeleteError(null);
    try {
      const res = await fetch(`/api/projects/${encodeURIComponent(target.id)}`, { method: "DELETE" });
      const data = await res.json().catch(() => null);
      if (!res.ok || !data?.success) {
        const detail = typeof data?.detail === "string" ? data.detail : null;
        setDeleteError(detail || `Could not delete the project (HTTP ${res.status}).`);
        return;
      }

      setProjects((prev) => prev.filter((p) => p.id !== target.id));
      setExportResults((prev) => {
        const next: Record<string, ExportResult> = {};
        for (const [clipId, result] of Object.entries(prev)) {
          if (!clipId.startsWith(`${target.id}-`)) next[clipId] = result;
        }
        return next;
      });
      // The open project was deleted: back to the empty home state
      if (activeProjectIdRef.current === target.id) {
        activeProjectIdRef.current = null;
        selectedClipIdRef.current = null;
        setActiveProjectId(null);
        setProjectDetails(null);
        setSelectedClip(null);
        setCaptions([]);
        setCropKeyframes([]);
        setIsEditorOpen(false);
        setStatusMessage(null);
      }
      setDeleteTarget(null);
    } catch (err) {
      setDeleteError("Could not reach the local backend. The project was not deleted.");
    } finally {
      setDeleting(false);
    }
  };

  const copyText = async (field: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedField(field);
      setTimeout(() => setCopiedField(null), 1500);
    } catch {
      // Clipboard not available: ignore
    }
  };

  // Save captions
  const handleCaptionsChange = async (updatedCaptions: CaptionCard[]) => {
    setCaptions(updatedCaptions);
    if (!activeProjectId || !selectedClip) return;
    patchClip(selectedClip.id, { captions: updatedCaptions });
    try {
      await fetch(`/api/projects/${activeProjectId}/clips/${selectedClip.id}/captions`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ captions: updatedCaptions })
      });
    } catch (err) {
      console.error("Failed to save captions", err);
    }
  };

  // Export clip via FFmpeg VideoToolbox
  const handleExport = async (clipToExport?: ClipCandidate) => {
    const target = clipToExport || selectedClip;
    if (!activeProjectId || !target) return;
    const setResult = (result: ExportResult) =>
      setExportResults((prev) => ({ ...prev, [target.id]: result }));
    setExporting(true);
    setExportingClipId(target.id);
    setResult({});

    try {
      const res = await fetch(`/api/projects/${activeProjectId}/clips/${target.id}/export`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          aspect_ratio: aspectRatio,
          caption_preset: captionPreset
        })
      });
      let data: any = null;
      try {
        data = await res.json();
      } catch {
        data = null;
      }
      if (res.ok && data?.success) {
        setResult({ url: data.download_url, warning: data.music?.message || undefined });
      } else {
        const detail = typeof data?.detail === "string" ? data.detail : null;
        setResult({ error: detail || `Export failed (HTTP ${res.status}).` });
      }
    } catch (err: any) {
      setResult({ error: "Could not reach the local backend during export. Is it still running?" });
    } finally {
      setExporting(false);
      setExportingClipId(null);
    }
  };

  const currentExport = selectedClip ? exportResults[selectedClip.id] : undefined;
  const exportSuccess = currentExport?.url || null;
  const exportError = currentExport?.error || null;

  // Re-run the pipeline for a failed project (reuses downloaded video + transcript)
  const handleRetry = async () => {
    if (!activeProjectId) return;
    setRetrying(true);
    try {
      const res = await fetch(`/api/projects/${activeProjectId}/retry`, { method: "POST" });
      if (!res.ok) {
        const data = await res.json().catch(() => null);
        alert(data?.detail || "Failed to retry project.");
      }
      setStatusMessage(null);
      await loadProject(activeProjectId, true);
    } catch (err) {
      alert("Network error retrying project.");
    } finally {
      setRetrying(false);
    }
  };

  // Export status box (shown on the page and inside the editor)
  const exportStatusBox = (
    <>
      {exporting && (
        <div className="p-3 rounded-xl bg-purple-500/10 border border-purple-500/30 flex items-center gap-2 text-xs text-purple-200">
          <Loader2 className="w-4 h-4 shrink-0 animate-spin text-purple-400" />
          <span>Exporting &quot;{selectedClip?.hook}&quot; with FFmpeg...</span>
        </div>
      )}

      {exportSuccess && !exporting && (
        <div className="p-3 rounded-xl bg-emerald-500/10 border border-emerald-500/30 flex items-center justify-between gap-3 text-xs text-emerald-300">
          <div className="flex items-center gap-1.5 min-w-0">
            <CheckCircle className="w-4 h-4 shrink-0 text-emerald-400" />
            <span className="truncate">Video ready: {selectedClip?.hook}</span>
          </div>
          <div className="flex items-center gap-2 shrink-0">
            <a
              href={exportSuccess}
              target="_blank"
              rel="noreferrer"
              className="px-3 py-1 rounded-lg border border-emerald-500/50 text-emerald-200 font-bold hover:bg-emerald-500/20 transition flex items-center gap-1"
            >
              <ExternalLink className="w-3 h-3" />
              Play
            </a>
            <a
              href={exportSuccess}
              download
              className="px-3 py-1 rounded-lg bg-emerald-500 text-black font-bold hover:bg-emerald-400 transition"
            >
              Download MP4
            </a>
          </div>
        </div>
      )}

      {currentExport?.warning && !exporting && (
        <div data-testid="export-warning" className="p-3 rounded-xl bg-amber-500/10 border border-amber-500/30 flex items-start gap-2 text-xs text-amber-200">
          <AlertCircle className="w-4 h-4 shrink-0 text-amber-400 mt-0.5" />
          <span className="break-words min-w-0">{currentExport.warning}</span>
        </div>
      )}

      {exportError && !exporting && (
        <div className="p-3 rounded-xl bg-red-500/10 border border-red-500/30 flex items-start gap-2 text-xs text-red-300">
          <AlertCircle className="w-4 h-4 shrink-0 text-red-400 mt-0.5" />
          <span className="break-words min-w-0">{exportError}</span>
        </div>
      )}
    </>
  );

  const formatSeconds = (sec: number) => {
    const mins = Math.floor(sec / 60);
    const remainder = Math.floor(sec % 60);
    return `${mins.toString().padStart(2, "0")}:${remainder.toString().padStart(2, "0")}`;
  };

  return (
    <div className="min-h-screen bg-[#08090d] text-slate-100 flex flex-col selection:bg-purple-500 selection:text-white">
      {/* 1. HEADER */}
      <header className="border-b border-white/[0.08] bg-[#0c0e15]/80 backdrop-blur-xl sticky top-0 z-40">
        <div className="max-w-7xl mx-auto px-4 sm:px-6 h-16 flex items-center justify-between">
          <div className="flex items-center gap-3">
            <div className="w-9 h-9 rounded-xl bg-gradient-to-tr from-purple-600 via-indigo-600 to-blue-500 flex items-center justify-center shadow-[0_0_15px_rgba(139,92,246,0.4)]">
              <Film className="w-4 h-4 text-white" />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <span className="font-extrabold text-base tracking-tight text-white">
                  AI CLIPPER
                </span>
                <span className="text-[10px] font-bold tracking-wider px-2 py-0.5 rounded-full bg-purple-500/15 text-purple-300 border border-purple-500/25 flex items-center gap-1">
                  <Zap className="w-2.5 h-2.5 fill-purple-300" /> M1 APPLE SILICON
                </span>
              </div>
              <p className="text-[11px] text-slate-400">
                AI-powered viral short-form video engine
              </p>
            </div>
          </div>

          <div className="flex items-center gap-3">
            <Link
              href="/social"
              className="flex items-center gap-2 px-3.5 py-1.5 rounded-xl bg-white/[0.05] hover:bg-white/[0.09] border border-white/[0.08] text-xs font-semibold text-slate-300 hover:text-white transition"
            >
              <Share2 className="w-3.5 h-3.5 text-slate-400" />
              Social Accounts
            </Link>
            <button
              onClick={() => setIsSettingsOpen(true)}
              className="flex items-center gap-2 px-3.5 py-1.5 rounded-xl bg-white/[0.05] hover:bg-white/[0.09] border border-white/[0.08] text-xs font-semibold text-slate-300 hover:text-white transition"
            >
              <SettingsIcon className="w-3.5 h-3.5 text-slate-400" />
              Settings
            </button>
          </div>
        </div>
      </header>

      {/* MAIN CONTAINER */}
      <main className="max-w-7xl mx-auto px-4 sm:px-6 py-6 flex-1 w-full space-y-6">
        {/* 2. IMPORT CARD */}
        <div
          ref={importSectionRef}
          className="glass-panel p-6 border border-white/[0.08] rounded-2xl grid grid-cols-1 md:grid-cols-2 gap-6 items-center"
        >
          {/* Left: Drag and drop area */}
          <div
            onDragOver={(e) => {
              e.preventDefault();
              setIsDraggingFile(true);
            }}
            onDragLeave={() => setIsDraggingFile(false)}
            onDrop={handleDrop}
            onClick={() => fileInputRef.current?.click()}
            className={`border-2 border-dashed rounded-xl p-6 text-center cursor-pointer transition-all flex flex-col items-center justify-center min-h-[140px] ${
              isDraggingFile
                ? "border-purple-500 bg-purple-500/10 shadow-[0_0_20px_rgba(139,92,246,0.2)]"
                : "border-white/[0.12] hover:border-purple-500/50 hover:bg-white/[0.02]"
            }`}
          >
            <input
              type="file"
              ref={fileInputRef}
              onChange={handleFileInputChange}
              accept=".mp4,.mov,.mkv,.webm,video/mp4,video/quicktime,video/x-matroska,video/webm"
              className="hidden"
            />
            <div className="w-10 h-10 rounded-full bg-purple-500/15 text-purple-400 flex items-center justify-center mb-2">
              <Upload className="w-5 h-5" />
            </div>
            <p className="text-sm font-semibold text-slate-100">
              Drop your video here
            </p>
            <p className="text-xs text-slate-400 mt-0.5">
              MP4, MOV, MKV, WebM
            </p>
            <span className="text-[10px] text-slate-500 mt-2">
              Max file size: 2GB • Local-first privacy
            </span>
            {uploadProgress !== null && (
              <p data-testid="upload-progress" className="text-xs font-semibold text-purple-300 mt-2 flex items-center gap-1.5">
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
                {uploadProgress < 100 ? `Uploading ${uploadProgress}%` : "Checking video..."}
              </p>
            )}
            {uploadError && (
              <p data-testid="upload-error" className="text-xs text-red-300 mt-2 flex items-start gap-1.5 text-left">
                <AlertCircle className="w-3.5 h-3.5 shrink-0 mt-0.5" />
                {uploadError}
              </p>
            )}
          </div>

          {/* Right: YouTube input with Analyze Video button */}
          <div className="flex flex-col justify-center space-y-3">
            <div className="flex items-center gap-2">
              <div className="h-px bg-white/[0.08] flex-1" />
              <span className="text-[11px] font-bold text-slate-500 uppercase tracking-wider">
                OR YOUTUBE URL
              </span>
              <div className="h-px bg-white/[0.08] flex-1" />
            </div>

            <form onSubmit={handleYoutubeSubmit} className="space-y-3">
              <div className="relative">
                <Video className="w-4 h-4 absolute left-3.5 top-1/2 -translate-y-1/2 text-slate-400" />
                <input
                  type="text"
                  placeholder="Paste YouTube URL (e.g. https://youtube.com/watch?v=...)"
                  value={youtubeUrl}
                  onChange={(e) => setYoutubeUrl(e.target.value)}
                  disabled={uploading}
                  className="w-full bg-black/40 border border-white/[0.1] rounded-xl pl-10 pr-4 py-2.5 text-xs text-white placeholder-slate-500 focus:border-purple-500 focus:ring-1 focus:ring-purple-500 transition"
                />
              </div>

              <div className="flex items-center justify-between gap-3">
                <span className="text-[10px] text-slate-500">
                  Transcribes locally with Whisper on M1
                </span>
                <button
                  type="submit"
                  disabled={uploading || !youtubeUrl.trim()}
                  className="px-5 py-2.5 rounded-xl glow-btn-purple text-xs font-bold uppercase tracking-wider disabled:opacity-50 flex items-center gap-2 transition"
                >
                  {uploading ? (
                    <>
                      <Loader2 className="w-3.5 h-3.5 animate-spin" />
                      Analyzing...
                    </>
                  ) : (
                    <>
                      <Sparkles className="w-3.5 h-3.5" />
                      Analyze Video
                    </>
                  )}
                </button>
              </div>
            </form>
          </div>
        </div>

        {/* 3. PROCESSING STATE */}
        {projectDetails && projectDetails.status === "processing" && (
          <div className="glass-panel-glow p-5 rounded-2xl space-y-4">
            <div className="flex items-center justify-between text-xs">
              <div className="flex items-center gap-2 font-bold text-purple-300">
                <Loader2 className="w-4 h-4 animate-spin text-purple-400" />
                <span>Processing Video: {projectDetails.stage}</span>
              </div>
              <div className="flex items-center gap-3 font-mono text-xs">
                <span className="text-slate-400">
                  Elapsed: {formatSeconds(elapsedSeconds)}
                </span>
                <span className="text-purple-400 font-bold">
                  {projectDetails.progress}%
                </span>
              </div>
            </div>

            {/* Glowing progress bar */}
            <div className="w-full h-2 bg-black/60 rounded-full overflow-hidden border border-white/[0.08]">
              <div
                className="h-full bg-gradient-to-r from-purple-500 via-indigo-500 to-pink-500 transition-all duration-300 rounded-full"
                style={{ width: `${projectDetails.progress}%` }}
              />
            </div>

            {statusMessage && (
              <p className="text-[11px] text-slate-400 break-words">{statusMessage}</p>
            )}

            {/* Pipeline Stage Badges */}
            <div className="grid grid-cols-2 sm:grid-cols-4 md:grid-cols-8 gap-1.5 text-[10px]">
              {[
                { name: "Downloading", match: ["download", "queued"] },
                { name: "Audio", match: ["audio"] },
                { name: "Whisper", match: ["transcrib"] },
                { name: "Gemini", match: ["gemini"] },
                { name: "Active Speaker", match: ["faces"] },
                { name: "Smart Crop", match: ["faces"] },
                { name: "Captions", match: ["faces"] },
                { name: "Ready", match: ["ready"] }
              ].map((stage) => {
                const stageName = String(projectDetails.stage || "").toLowerCase();
                const isActive = stage.match.some((m) => stageName.includes(m));
                return (
                  <div
                    key={stage.name}
                    className={`px-2 py-1.5 rounded-lg text-center font-medium border ${
                      isActive
                        ? "bg-purple-600/30 border-purple-500 text-purple-200 shadow-[0_0_10px_rgba(139,92,246,0.4)]"
                        : "bg-white/[0.03] border-white/[0.06] text-slate-500"
                    }`}
                  >
                    {stage.name}
                  </div>
                );
              })}
            </div>
          </div>
        )}

        {/* 3b. FAILED / CANCELLED STATE */}
        {projectDetails && ["failed", "cancelled"].includes(projectDetails.status) && (
          <div className="p-5 rounded-2xl border border-red-500/40 bg-red-500/[0.07] space-y-3">
            <div className="flex items-start gap-3">
              <AlertCircle className="w-5 h-5 shrink-0 text-red-400 mt-0.5" />
              <div className="min-w-0 space-y-1">
                <p className="text-sm font-bold text-red-200">
                  {projectDetails.status === "cancelled" ? "Processing cancelled" : "Processing failed"}
                </p>
                <p className="text-xs text-red-200/90 leading-relaxed break-words">
                  {projectDetails.error_message || "The pipeline stopped before finishing."}
                </p>
              </div>
            </div>
            <button
              onClick={handleRetry}
              disabled={retrying}
              className="px-4 py-2 rounded-xl bg-red-500/20 hover:bg-red-500/30 border border-red-500/50 text-xs font-bold text-red-100 transition flex items-center gap-1.5 disabled:opacity-50"
            >
              {retrying ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <RefreshCw className="w-3.5 h-3.5" />}
              Retry (reuses downloaded video &amp; transcript)
            </button>
          </div>
        )}

        {/* 4. RESULTS SECTION & EMPTY STATE */}
        <div className="space-y-4">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <Flame className="w-5 h-5 text-red-500" />
              <h2 className="font-extrabold text-base tracking-tight text-white">
                Top Viral Clips
              </h2>
            </div>
            {projectDetails && (
              <span className="text-xs text-slate-400 truncate max-w-[260px]">
                {projectDetails.title}
              </span>
            )}
          </div>

          {!isEditorOpen && exportStatusBox}

          {/* EMPTY STATE */}
          {!projectDetails?.clips || projectDetails.clips.length === 0 ? (
            <div className="glass-panel p-12 text-center rounded-2xl border-dashed border-white/[0.1] flex flex-col items-center justify-center space-y-3">
              <div className="w-14 h-14 rounded-2xl bg-white/[0.04] border border-white/[0.08] flex items-center justify-center text-2xl shadow-inner">
                🎬
              </div>
              <h3 className="font-bold text-base text-slate-200">
                No clips yet
              </h3>
              <p className="text-xs text-slate-400 max-w-md leading-relaxed">
                Import a YouTube video or local video to discover your highest-potential viral moments.
              </p>
              <button
                onClick={() => importSectionRef.current?.scrollIntoView({ behavior: "smooth" })}
                className="mt-2 px-4 py-2 rounded-xl bg-purple-600 hover:bg-purple-500 text-xs font-semibold text-white shadow-[0_0_15px_rgba(139,92,246,0.3)] transition flex items-center gap-1.5"
              >
                <Upload className="w-3.5 h-3.5" />
                Import Video
              </button>
            </div>
          ) : (
            /* CLIPS CARDS GRID */
            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
              {projectDetails.clips.map((clip: ClipCandidate, index: number) => {
                const isSelected = selectedClip?.id === clip.id;
                return (
                  <div
                    key={clip.id}
                    className={`glass-card p-5 rounded-2xl flex flex-col justify-between border transition-all ${
                      isSelected
                        ? "border-purple-500/70 bg-purple-950/20 shadow-[0_0_20px_rgba(139,92,246,0.2)]"
                        : "border-white/[0.08] hover:border-white/[0.16]"
                    }`}
                  >
                    <div className="space-y-3">
                      {/* Top Badges */}
                      <div className="flex items-center justify-between gap-2">
                        <div className="flex items-center gap-1.5">
                          <span className="font-black text-xs text-slate-400">
                            #{index + 1}
                          </span>
                          {clip.must_post_first && (
                            <span className="glow-badge-must-post text-[10px] font-black uppercase tracking-wider px-2 py-0.5 rounded-full flex items-center gap-1">
                              <Flame className="w-3 h-3 fill-red-500 text-red-500" />
                              MUST POST FIRST
                            </span>
                          )}
                          <span className="text-[10px] font-bold uppercase tracking-wider px-2 py-0.5 rounded-full bg-white/[0.08] text-slate-300">
                            {clip.category}
                          </span>
                        </div>

                        {/* Viral Score Badge */}
                        <div className="bg-red-500/15 border border-red-500/30 px-2.5 py-0.5 rounded-lg text-red-400 font-extrabold text-xs flex items-center gap-1">
                          <Zap className="w-3 h-3 fill-red-400" />
                          <span>{clip.viral_score}/100</span>
                        </div>
                      </div>

                      {/* Prominent Hook Headline */}
                      <h3 className="font-extrabold text-sm sm:text-base text-white leading-snug line-clamp-2">
                        &quot;{clip.hook}&quot;
                      </h3>

                      {/* Timestamp & Duration */}
                      <div className="flex items-center gap-3 text-xs text-slate-400 font-mono">
                        <span className="flex items-center gap-1">
                          <Clock className="w-3.5 h-3.5 text-slate-500" />
                          {formatSeconds(clip.start)} ➔ {formatSeconds(clip.end)}
                        </span>
                        <span>•</span>
                        <span>{clip.duration.toFixed(0)}s</span>
                      </div>

                      {/* Short Explanation */}
                      <p className="text-xs text-slate-400 line-clamp-2 leading-relaxed bg-black/30 p-2.5 rounded-xl border border-white/[0.04]">
                        {clip.reason || clip.opening_sentence}
                      </p>

                      {clip.text_overlay && (
                        <p className="text-[11px] font-bold uppercase tracking-wide text-amber-300/90 truncate">
                          Overlay: {clip.text_overlay}
                        </p>
                      )}

                      {exportResults[clip.id]?.url && (
                        <a
                          href={exportResults[clip.id].url}
                          download
                          className="inline-flex items-center gap-1 text-[11px] font-semibold text-emerald-300 hover:text-emerald-200"
                        >
                          <CheckCircle className="w-3 h-3" /> Exported — Download MP4
                        </a>
                      )}
                    </div>

                    {/* Actions: [Preview], [Edit], [Export] */}
                    <div className="mt-4 pt-3 border-t border-white/[0.06] flex items-center gap-2">
                      <button
                        onClick={() => selectClip(clip, true)}
                        className="flex-1 py-2 px-3 rounded-xl bg-white/[0.06] hover:bg-white/[0.12] border border-white/[0.08] text-xs font-semibold text-white transition flex items-center justify-center gap-1.5"
                      >
                        <Play className="w-3.5 h-3.5 fill-white" />
                        Preview
                      </button>

                      <button
                        onClick={() => selectClip(clip, true)}
                        className="py-2 px-3 rounded-xl bg-white/[0.06] hover:bg-white/[0.12] border border-white/[0.08] text-xs font-semibold text-slate-300 hover:text-white transition flex items-center justify-center gap-1"
                      >
                        <Edit3 className="w-3.5 h-3.5" />
                        Edit
                      </button>

                      <button
                        onClick={() => {
                          selectClip(clip);
                          handleExport(clip);
                        }}
                        disabled={exporting}
                        className="py-2 px-3.5 rounded-xl glow-btn-fire text-xs font-bold text-white transition flex items-center justify-center gap-1 shrink-0"
                      >
                        {exporting && exportingClipId === clip.id ? (
                          <Loader2 className="w-3.5 h-3.5 animate-spin" />
                        ) : (
                          <Download className="w-3.5 h-3.5" />
                        )}
                        Export
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>

        {/* 5. EDITOR & PREVIEW MODAL / DRAWER */}
        {isEditorOpen && selectedClip && projectDetails && (
          <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 backdrop-blur-md p-4 overflow-y-auto">
            <div className="glass-panel-glow w-full max-w-5xl p-6 rounded-2xl relative my-8 space-y-5 max-h-[90vh] overflow-y-auto">
              {/* Header */}
              <div className="flex items-center justify-between border-b border-white/[0.08] pb-4">
                <div className="flex items-center gap-3">
                  <div className="p-2 rounded-xl bg-purple-500/20 text-purple-400">
                    <Sliders className="w-5 h-5" />
                  </div>
                  <div>
                    <h2 className="font-bold text-lg text-white">
                      Clip Studio & Remotion Preview
                    </h2>
                    <p className="text-xs text-slate-400">
                      {selectedClip.hook} • {selectedClip.duration.toFixed(1)}s
                    </p>
                  </div>
                </div>

                <div className="flex items-center gap-3">
                  {/* Aspect Ratio Selector */}
                  <div className="flex items-center gap-1 bg-black/50 p-1 rounded-xl border border-white/[0.08]">
                    {(["9:16", "1:1", "16:9"] as const).map((ar) => (
                      <button
                        key={ar}
                        onClick={() => setAspectRatio(ar)}
                        className={`px-3 py-1 rounded-lg text-xs font-bold transition ${
                          aspectRatio === ar
                            ? "bg-purple-600 text-white shadow"
                            : "text-slate-400 hover:text-white"
                        }`}
                      >
                        {ar}
                      </button>
                    ))}
                  </div>

                  <button
                    onClick={() => setIsEditorOpen(false)}
                    className="p-1.5 rounded-lg text-slate-400 hover:text-white hover:bg-white/[0.1] transition"
                  >
                    <X className="w-5 h-5" />
                  </button>
                </div>
              </div>

              {/* 2-Column Studio Grid */}
              <div className="grid grid-cols-1 lg:grid-cols-12 gap-6 items-start">
                {/* Left: Video Preview */}
                <div className="lg:col-span-6 flex justify-center">
                  <RemotionPreview
                    videoSrc={projectDetails.media_url || ""}
                    startTime={selectedClip.start}
                    endTime={selectedClip.end}
                    aspectRatio={aspectRatio}
                    cropKeyframes={cropKeyframes}
                    captions={captions}
                    captionPreset={captionPreset}
                    hookText={selectedClip.hook}
                    musicSrc={music?.enabled && !music.error ? music.url || "" : ""}
                    musicVolume={music?.volume ?? 0.5}
                    onManualReframe={handleManualReframe}
                    onResetToAI={handleResetCrop}
                  />
                </div>

                {/* Right: Caption & Settings Editor */}
                <div className="lg:col-span-6 space-y-5">
                  <CaptionEditor
                    captions={captions}
                    activePreset={captionPreset}
                    onPresetChange={setCaptionPreset}
                    onCaptionsChange={handleCaptionsChange}
                  />

                  {/* Viral notes from Gemini */}
                  <div className="p-4 rounded-xl bg-white/[0.03] border border-white/[0.08] space-y-2.5 text-xs">
                    <div>
                      <p className="text-[10px] font-bold uppercase tracking-wider text-slate-500">Opening line (first 3s)</p>
                      <p className="text-slate-200 leading-relaxed">&quot;{selectedClip.opening_sentence}&quot;</p>
                    </div>
                    {selectedClip.comment_potential && (
                      <div>
                        <p className="text-[10px] font-bold uppercase tracking-wider text-slate-500">Comment / debate potential</p>
                        <p className="text-slate-300 leading-relaxed">{selectedClip.comment_potential}</p>
                      </div>
                    )}
                    {[
                      { key: "overlay", label: "Suggested text overlay", value: selectedClip.text_overlay },
                      { key: "caption", label: "Short caption", value: selectedClip.short_caption }
                    ]
                      .filter((item) => item.value)
                      .map((item) => (
                        <div key={item.key} className="flex items-start justify-between gap-3">
                          <div className="min-w-0">
                            <p className="text-[10px] font-bold uppercase tracking-wider text-slate-500">{item.label}</p>
                            <p className="text-amber-200 leading-relaxed break-words">{item.value}</p>
                          </div>
                          <button
                            onClick={() => copyText(item.key, item.value as string)}
                            className="shrink-0 px-2 py-1 rounded-lg bg-white/[0.06] hover:bg-white/[0.12] border border-white/[0.08] text-[10px] font-semibold text-slate-300"
                          >
                            {copiedField === item.key ? "Copied" : "Copy"}
                          </button>
                        </div>
                      ))}
                  </div>

                  {activeProjectId && (
                    <SocialCaptionPanel
                      projectId={activeProjectId}
                      clipId={selectedClip.id}
                      caption={selectedClip.social_caption || ""}
                      generationError={selectedClip.social_caption_error || ""}
                      onCaptionChange={(caption) => patchClip(selectedClip.id, { social_caption: caption })}
                    />
                  )}

                  {activeProjectId && (
                    <MusicPanel
                      projectId={activeProjectId}
                      clipId={selectedClip.id}
                      music={music}
                      onMusicChange={(next) => {
                        setMusic(next);
                        patchClip(selectedClip.id, { music: next });
                      }}
                    />
                  )}

                  {/* Export Box */}
                  <div className="p-4 rounded-xl bg-white/[0.03] border border-white/[0.08] space-y-3">
                    <div className="flex items-center justify-between text-xs text-slate-400">
                      <span>M1 Hardware Encoder: VideoToolbox H.264 + AAC</span>
                      <span className="font-mono text-purple-400">
                        {aspectRatio === "9:16" ? "1080×1920" : aspectRatio === "1:1" ? "1080×1080" : "1920×1080"} @ 30fps
                      </span>
                    </div>

                    <button
                      onClick={() => handleExport()}
                      disabled={exporting}
                      className="w-full py-3 rounded-xl glow-btn-fire text-xs font-bold uppercase tracking-wider flex items-center justify-center gap-2"
                    >
                      {exporting ? (
                        <>
                          <Loader2 className="w-4 h-4 animate-spin" />
                          Encoding via VideoToolbox...
                        </>
                      ) : (
                        <>
                          <Download className="w-4 h-4" />
                          Export {aspectRatio} MP4
                        </>
                      )}
                    </button>

                    {exportStatusBox}
                  </div>
                </div>
              </div>
            </div>
          </div>
        )}

        {/* 6. RECENT PROJECTS LIST */}
        {projects.length > 0 && (
          <div className="glass-panel p-5 rounded-2xl space-y-3">
            <h3 className="text-xs font-bold uppercase tracking-wider text-slate-400 flex items-center gap-2">
              <Clock className="w-3.5 h-3.5 text-purple-400" />
              Recent Projects ({projects.length})
            </h3>
            <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-3 gap-3">
              {projects.map((p) => (
                <div
                  key={p.id}
                  onClick={() => loadProject(p.id)}
                  className={`p-3.5 rounded-xl border cursor-pointer transition ${
                    activeProjectId === p.id
                      ? "bg-purple-950/30 border-purple-500/60"
                      : "bg-white/[0.03] border-white/[0.06] hover:border-white/[0.14]"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2 text-xs font-semibold text-white mb-1">
                    <span className="truncate min-w-0">{p.title}</span>
                    <div className="flex items-center gap-1 shrink-0">
                      <span className="text-[10px] text-slate-400 uppercase font-mono">
                        {p.source_type}
                      </span>
                      <div className="relative">
                        <button
                          type="button"
                          aria-label={`Project actions for ${p.title}`}
                          data-project-menu={p.id}
                          onClick={(e) => {
                            e.stopPropagation();
                            setMenuProjectId((prev) => (prev === p.id ? null : p.id));
                          }}
                          className="p-1 -mr-1 rounded-md text-slate-500 hover:text-white hover:bg-white/[0.1] transition"
                        >
                          <MoreVertical className="w-3.5 h-3.5" />
                        </button>
                        {menuProjectId === p.id && (
                          <div
                            onClick={(e) => e.stopPropagation()}
                            className="absolute right-0 top-6 z-30 min-w-[130px] rounded-lg border border-white/[0.12] bg-[#12141d] shadow-xl py-1"
                          >
                            <button
                              type="button"
                              data-project-delete={p.id}
                              onClick={() => {
                                setMenuProjectId(null);
                                setDeleteError(null);
                                setDeleteTarget(p);
                              }}
                              className="w-full px-3 py-1.5 text-left text-xs font-medium text-red-300 hover:bg-red-500/15 flex items-center gap-2"
                            >
                              <Trash2 className="w-3.5 h-3.5" />
                              Delete
                            </button>
                          </div>
                        )}
                      </div>
                    </div>
                  </div>
                  <div className="flex items-center justify-between text-[11px] text-slate-400">
                    <span className="capitalize">{p.status}</span>
                    <span>{p.clip_count} clips</span>
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}
      </main>

      {/* Delete Project Confirmation */}
      {deleteTarget && (
        <div
          className="fixed inset-0 z-[60] flex items-center justify-center bg-black/75 backdrop-blur-sm p-4"
          onClick={closeDeleteDialog}
        >
          <div
            role="dialog"
            aria-modal="true"
            aria-labelledby="delete-project-title"
            onClick={(e) => e.stopPropagation()}
            className="w-full max-w-md rounded-2xl border border-white/[0.12] bg-[#10121a] p-6 space-y-4 shadow-2xl"
          >
            <div className="flex items-start gap-3">
              <div className="p-2 rounded-xl bg-red-500/15 text-red-400 shrink-0">
                <Trash2 className="w-5 h-5" />
              </div>
              <div className="min-w-0 space-y-1.5">
                <h2 id="delete-project-title" className="text-base font-bold text-white">
                  Delete this project?
                </h2>
                <p className="text-xs text-slate-300 leading-relaxed">
                  This will permanently remove the project, source video, transcript, clips, previews, exports, and cached assets.
                </p>
                <p className="text-xs text-slate-500 truncate">{deleteTarget.title}</p>
              </div>
            </div>

            {deleteError && (
              <div className="p-3 rounded-xl bg-red-500/10 border border-red-500/30 flex items-start gap-2 text-xs text-red-300">
                <AlertCircle className="w-4 h-4 shrink-0 text-red-400 mt-0.5" />
                <span className="break-words min-w-0">{deleteError}</span>
              </div>
            )}

            <div className="flex justify-end gap-2 pt-1">
              <button
                type="button"
                onClick={closeDeleteDialog}
                disabled={deleting}
                className="px-4 py-2 rounded-xl border border-white/[0.12] bg-white/[0.05] hover:bg-white/[0.1] text-xs font-semibold text-slate-200 transition disabled:opacity-50"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={confirmDeleteProject}
                disabled={deleting}
                className="px-4 py-2 rounded-xl bg-red-600 hover:bg-red-500 text-xs font-bold text-white transition flex items-center gap-1.5 disabled:opacity-60"
              >
                {deleting ? (
                  <>
                    <Loader2 className="w-3.5 h-3.5 animate-spin" />
                    Deleting...
                  </>
                ) : (
                  "Delete"
                )}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Settings Modal */}
      <SettingsModal isOpen={isSettingsOpen} onClose={() => setIsSettingsOpen(false)} />
    </div>
  );
}
