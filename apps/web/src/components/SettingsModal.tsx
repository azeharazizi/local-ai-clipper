"use client";

import React, { useState, useEffect } from "react";
import { Key, ShieldCheck, Cpu, X, CheckCircle, AlertCircle, Loader2 } from "lucide-react";

interface SettingsModalProps {
  isOpen: boolean;
  onClose: () => void;
}

export const SettingsModal: React.FC<SettingsModalProps> = ({ isOpen, onClose }) => {
  const [apiKey, setApiKey] = useState("");
  const [model, setModel] = useState("");
  const [whisperProfile, setWhisperProfile] = useState("BALANCED");
  const [whisperProfiles, setWhisperProfiles] = useState<Record<string, string>>({});
  const [whisperLanguage, setWhisperLanguage] = useState("id");
  const [maskedKey, setMaskedKey] = useState("");
  const [isConfigured, setIsConfigured] = useState(false);
  const [availableModels, setAvailableModels] = useState<string[]>([]);
  const [modelsLoading, setModelsLoading] = useState(false);
  const [loading, setLoading] = useState(false);
  const [testResult, setTestResult] = useState<{ success: boolean; message: string } | null>(null);

  useEffect(() => {
    if (isOpen) {
      fetchSettings();
    }
  }, [isOpen]);

  const fetchSettings = async () => {
    try {
      const res = await fetch("/api/settings");
      const data = await res.json();
      setIsConfigured(data.gemini_api_key_configured);
      setMaskedKey(data.gemini_api_key_masked);
      setWhisperProfile(data.whisper_profile || "BALANCED");
      setWhisperProfiles(data.whisper_profiles || {});
      setWhisperLanguage(data.whisper_language || "id");
      const currentModel = data.gemini_model || "";
      // Always fetch available models when settings are loaded
      await fetchAvailableModels(currentModel);
    } catch (err) {
      console.error("Failed to load settings:", err);
    }
  };

  const fetchAvailableModels = async (currentModel: string) => {
    setModelsLoading(true);
    try {
      const res = await fetch("/api/settings/models");
      const data = await res.json();
      const models: string[] = data.models || [];
      setAvailableModels(models);

      if (models.length > 0) {
        // If the currently configured model is in the list, keep it
        if (currentModel && models.includes(currentModel)) {
          setModel(currentModel);
        } else {
          // Auto-select best Flash model
          const bestModel = selectBestModel(models);
          setModel(bestModel);
        }
      } else {
        // No models available - keep whatever was configured but show warning
        setModel(currentModel || "");
      }
    } catch (err) {
      console.error("Failed to fetch available models:", err);
      setAvailableModels([]);
    } finally {
      setModelsLoading(false);
    }
  };

  const selectBestModel = (models: string[]): string => {
    // Priority: newest flash > older flash > newest pro > anything
    const priorities = [
      // Prefer latest stable flash models
      (m: string) => /gemini-2\.\d+-flash$/i.test(m),
      // Then flash-lite or flash variants
      (m: string) => /gemini-2\.\d+-flash/i.test(m),
      // Then 1.5 flash
      (m: string) => /gemini-1\.5-flash/i.test(m),
      // Then any flash
      (m: string) => /flash/i.test(m),
      // Then pro models
      (m: string) => /pro/i.test(m),
    ];

    for (const check of priorities) {
      const match = models.find(check);
      if (match) return match;
    }
    // Fallback to first model
    return models[0];
  };

  const handleTestConnection = async () => {
    setLoading(true);
    setTestResult(null);
    try {
      const res = await fetch("/api/settings/test-connection", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ api_key: apiKey || undefined, model })
      });
      const data = await res.json();
      if (data.success) {
        setTestResult({ success: true, message: `Connected to Gemini (${data.model}) successfully!` });
      } else {
        setTestResult({ success: false, message: data.error || "Connection failed." });
      }
    } catch (err: any) {
      setTestResult({ success: false, message: "Network error contacting local server." });
    } finally {
      setLoading(false);
    }
  };

  const handleSave = async () => {
    setLoading(true);
    try {
      const res = await fetch("/api/settings/save", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ api_key: apiKey, model, whisper_profile: whisperProfile })
      });
      const data = await res.json();
      if (data.success) {
        setTestResult({ success: true, message: "Configuration saved securely!" });
        setApiKey("");
        fetchSettings();
      }
    } catch (err) {
      setTestResult({ success: false, message: "Failed to save settings." });
    } finally {
      setLoading(false);
    }
  };

  if (!isOpen) return null;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-md p-4">
      <div className="glass-panel-glow w-full max-w-lg p-6 rounded-2xl relative">
        <button
          onClick={onClose}
          className="absolute top-4 right-4 text-gray-400 hover:text-white transition p-1"
        >
          <X className="w-5 h-5" />
        </button>

        <div className="flex items-center gap-3 mb-6">
          <div className="p-2.5 rounded-xl bg-purple-500/20 text-purple-400">
            <Key className="w-6 h-6" />
          </div>
          <div>
            <h2 className="text-xl font-bold tracking-tight">AI Clipper Settings</h2>
            <p className="text-xs text-gray-400">Configure Google Gemini API & local Apple Silicon engine</p>
          </div>
        </div>

        <div className="space-y-5">
          {/* Status Indicator */}
          <div className="p-3.5 rounded-xl bg-white/5 border border-white/10 flex items-center justify-between">
            <div className="flex items-center gap-2.5">
              <ShieldCheck className={`w-5 h-5 ${isConfigured ? "text-emerald-400" : "text-amber-400"}`} />
              <span className="text-sm">
                API Key Status:{" "}
                <span className={`font-semibold ${isConfigured ? "text-emerald-400" : "text-amber-400"}`}>
                  {isConfigured ? `Configured (${maskedKey})` : "Not Configured (Offline Mode)"}
                </span>
              </span>
            </div>
          </div>

          {/* Gemini API Key input */}
          <div>
            <label className="block text-xs font-medium text-gray-300 mb-1.5 uppercase tracking-wider">
              Gemini API Key
            </label>
            <input
              type="password"
              placeholder={isConfigured ? "Enter new key to replace existing..." : "AIzaSy..."}
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
              className="w-full bg-black/50 border border-white/10 rounded-xl px-4 py-2.5 text-sm text-white placeholder-gray-500 focus:outline-none focus:border-purple-500 transition"
            />
            <p className="text-[11px] text-gray-400 mt-1">
              Never exposed to frontend code or logs. Stored exclusively in local backend.
            </p>
          </div>

          {/* Model Selector - dynamically populated */}
          <div>
            <label className="block text-xs font-medium text-gray-300 mb-1.5 uppercase tracking-wider flex items-center gap-1.5">
              <Cpu className="w-3.5 h-3.5 text-purple-400" />
              Gemini Model
              {modelsLoading && <Loader2 className="w-3 h-3 animate-spin text-purple-400" />}
            </label>
            <select
              value={model}
              onChange={(e) => setModel(e.target.value)}
              className="w-full bg-black/50 border border-white/10 rounded-xl px-4 py-2.5 text-sm text-white focus:outline-none focus:border-purple-500 transition"
              disabled={modelsLoading}
            >
              {availableModels.length === 0 && !modelsLoading && (
                <option value="">No models available — check API key</option>
              )}
              {availableModels.map((m) => (
                <option key={m} value={m}>
                  {m}
                </option>
              ))}
            </select>
            {availableModels.length > 0 && (
              <p className="text-[11px] text-gray-400 mt-1">
                {availableModels.length} model{availableModels.length !== 1 ? "s" : ""} available for your API key.
              </p>
            )}
          </div>

          {/* Local transcription model */}
          <div>
            <label className="block text-xs font-medium text-gray-300 mb-1.5 uppercase tracking-wider flex items-center gap-1.5">
              <Cpu className="w-3.5 h-3.5 text-purple-400" />
              Whisper Transcription (local)
            </label>
            <select
              value={whisperProfile}
              onChange={(e) => setWhisperProfile(e.target.value)}
              className="w-full bg-black/50 border border-white/10 rounded-xl px-4 py-2.5 text-sm text-white focus:outline-none focus:border-purple-500 transition"
            >
              <option value="FAST">FAST — tiny (quickest, lowest accuracy)</option>
              <option value="BALANCED">BALANCED — small (recommended for M1)</option>
              <option value="ACCURATE">ACCURATE — large-v3-turbo (best Indonesian, ~3x slower)</option>
            </select>
            <p className="text-[11px] text-gray-400 mt-1">
              Language: {whisperLanguage}. Model: {whisperProfiles[whisperProfile] || "-"}. Applies to new imports; captions are built from this transcript.
            </p>
          </div>

          {/* Test connection alert */}
          {testResult && (
            <div
              className={`p-3 rounded-xl text-xs flex items-center gap-2 ${
                testResult.success
                  ? "bg-emerald-500/10 border border-emerald-500/30 text-emerald-300"
                  : "bg-red-500/10 border border-red-500/30 text-red-300"
              }`}
            >
              {testResult.success ? <CheckCircle className="w-4 h-4 shrink-0" /> : <AlertCircle className="w-4 h-4 shrink-0" />}
              <span>{testResult.message}</span>
            </div>
          )}

          {/* Action buttons */}
          <div className="flex gap-3 pt-2">
            <button
              onClick={handleTestConnection}
              disabled={loading || !model}
              className="flex-1 py-2.5 rounded-xl border border-white/15 bg-white/5 hover:bg-white/10 text-xs font-semibold tracking-wide transition flex items-center justify-center gap-2"
            >
              {loading ? <Loader2 className="w-4 h-4 animate-spin" /> : "Test Connection"}
            </button>
            <button
              onClick={handleSave}
              disabled={loading || !model}
              className="flex-1 py-2.5 rounded-xl glow-btn-purple text-xs font-semibold tracking-wide transition flex items-center justify-center gap-2"
            >
              Save Configuration
            </button>
          </div>
        </div>
      </div>
    </div>
  );
};
