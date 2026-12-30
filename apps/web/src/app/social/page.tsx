"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import {
  ArrowLeft,
  Share2,
  CheckCircle,
  AlertCircle,
  Loader2,
  Link2,
  Unplug,
  RefreshCw,
  ExternalLink,
  ShieldCheck,
  ShieldAlert,
} from "lucide-react";

interface SocialPlatform {
  id: string;
  name: string;
  api: string;
  status: "not_connected" | "connected" | "expired";
  username: string;
  integration_implemented: boolean;
  app_configured: boolean;
  missing_env: string[];
  can_connect: boolean;
  blocked_reason: string;
  redirect_uri: string;
  profile_scopes: string[];
  publish_scopes: string[];
  granted_scopes: string[];
  can_publish: boolean;
  prerequisites: string[];
  docs_url: string;
}

const STATUS_STYLE: Record<SocialPlatform["status"], { label: string; className: string }> = {
  connected: { label: "Connected", className: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30" },
  expired: { label: "Authentication expired", className: "bg-amber-500/15 text-amber-300 border-amber-500/30" },
  not_connected: { label: "Not Connected", className: "bg-white/[0.05] text-slate-400 border-white/[0.1]" },
};

/** Why the login did not end in a connected account (error codes sent back by the backend). */
const CONNECT_ERRORS: Record<string, string> = {
  access_denied: "You cancelled the login or declined the permission. Nothing was connected.",
  invalid_state: "This login attempt was not started here or has expired. Click Connect again.",
  token_exchange_failed: "The platform refused to issue a token. Check the app credentials and redirect URI.",
  missing_scope: "The permission to read the account was not granted, so it could not be connected.",
  no_channel: "This Google account has no YouTube channel. Create a channel first, then connect again.",
  profile_failed: "The login worked, but the account details could not be read. Nothing was connected.",
  network_error: "The platform could not be reached. Check your internet connection and try again.",
  not_configured: "Developer app credentials are missing in .env.",
  provider_error: "The platform reported an error during login. Nothing was connected.",
};

export default function SocialAccountsPage() {
  const [platforms, setPlatforms] = useState<SocialPlatform[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  // Platform whose connect / disconnect request is in flight
  const [busy, setBusy] = useState<string | null>(null);

  const load = async () => {
    try {
      const res = await fetch("/api/social/accounts");
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || `Could not load social accounts (HTTP ${res.status}).`);
      const list: SocialPlatform[] = data.platforms || [];
      setPlatforms(list);
      return list;
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not reach the local backend. Is it still running?");
      return [];
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    // Back from a platform's consent screen: the backend reports the outcome in the URL
    const params = new URLSearchParams(window.location.search);
    const returnedFrom = params.get("platform");
    const failure = params.get("error");
    const detail = params.get("detail");
    if (returnedFrom) window.history.replaceState(null, "", window.location.pathname);

    load().then((list) => {
      const platform = list.find((p) => p.id === returnedFrom);
      if (!platform) return;
      if (failure) {
        const message = CONNECT_ERRORS[failure] || CONNECT_ERRORS.provider_error;
        setError(`${platform.name}: ${message}${detail ? ` (${detail})` : ""}`);
      } else if (platform.status === "connected") {
        // Shown only when the backend really holds the connected account
        setNotice(`${platform.name} account connected${platform.username ? `: ${platform.username}` : ""}.`);
      }
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Opens the platform's own login / consent page; the backend builds the URL
  const connect = async (platform: SocialPlatform, permission: "profile" | "publish") => {
    setBusy(platform.id);
    setError(null);
    setNotice(null);
    try {
      const res = await fetch(`/api/social/${platform.id}/connect`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ permission }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.authorize_url) throw new Error(data.detail || `Could not start the ${platform.name} login.`);
      window.location.href = data.authorize_url;
    } catch (err) {
      setError(err instanceof Error ? err.message : `Could not start the ${platform.name} login.`);
      setBusy(null);
    }
  };

  const disconnect = async (platform: SocialPlatform) => {
    setBusy(platform.id);
    setError(null);
    setNotice(null);
    try {
      const res = await fetch(`/api/social/${platform.id}/disconnect`, { method: "POST" });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || `Could not disconnect ${platform.name}.`);
      setNotice(
        data.revoked
          ? `${platform.name} account disconnected and access revoked.`
          : `${platform.name} account removed from AI Clipper, but the platform did not confirm the revocation. Remove the app's access in your ${platform.name} account settings.`
      );
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : `Could not disconnect ${platform.name}.`);
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="min-h-screen bg-[#08090d] text-slate-100 flex flex-col selection:bg-purple-500 selection:text-white">
      <header className="border-b border-white/[0.08] bg-[#0c0e15]/80 backdrop-blur-xl sticky top-0 z-40">
        <div className="max-w-7xl mx-auto px-4 sm:px-6 h-16 flex items-center justify-between">
          <div className="flex items-center gap-3">
            <div className="w-9 h-9 rounded-xl bg-gradient-to-tr from-purple-600 via-indigo-600 to-blue-500 flex items-center justify-center shadow-[0_0_15px_rgba(139,92,246,0.4)]">
              <Share2 className="w-4 h-4 text-white" />
            </div>
            <div>
              <span className="font-extrabold text-base tracking-tight text-white">Social Accounts</span>
              <p className="text-[11px] text-slate-400">Connect your own accounts to publish clips</p>
            </div>
          </div>
          <Link
            href="/"
            className="flex items-center gap-2 px-3.5 py-1.5 rounded-xl bg-white/[0.05] hover:bg-white/[0.09] border border-white/[0.08] text-xs font-semibold text-slate-300 hover:text-white transition"
          >
            <ArrowLeft className="w-3.5 h-3.5 text-slate-400" />
            Back to Clipper
          </Link>
        </div>
      </header>

      <main className="max-w-7xl w-full mx-auto px-4 sm:px-6 py-6 space-y-4">
        <p className="text-xs text-slate-400 leading-relaxed max-w-3xl">
          Accounts are connected through each platform&apos;s official OAuth login. AI Clipper never asks for
          your social media password, and nothing is published until you publish a clip yourself.
        </p>

        {loading && (
          <div className="flex items-center gap-2 text-xs text-slate-400">
            <Loader2 className="w-4 h-4 animate-spin" /> Loading social accounts...
          </div>
        )}

        {error && (
          <p className="text-xs text-red-300 flex items-start gap-1.5" data-testid="social-error">
            <AlertCircle className="w-3.5 h-3.5 shrink-0 mt-0.5" />
            {error}
          </p>
        )}

        {notice && (
          <p className="text-xs text-emerald-300 flex items-start gap-1.5" data-testid="social-notice">
            <CheckCircle className="w-3.5 h-3.5 shrink-0 mt-0.5" />
            {notice}
          </p>
        )}

        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {platforms.map((p) => {
            const status = STATUS_STYLE[p.status] || STATUS_STYLE.not_connected;
            const connected = p.status !== "not_connected";
            return (
              <div key={p.id} data-testid={`social-${p.id}`} className="glass-panel p-5 rounded-2xl space-y-4">
                <div className="flex items-start justify-between gap-3">
                  <div className="min-w-0">
                    <h2 className="text-sm font-bold text-white">{p.name}</h2>
                    <p className="text-[11px] text-slate-500">{p.api}</p>
                    {p.username && <p className="text-xs text-slate-300 mt-1 break-words">{p.username}</p>}
                  </div>
                  <span
                    data-testid={`social-${p.id}-status`}
                    className={`shrink-0 text-[10px] font-bold uppercase tracking-wider px-2 py-0.5 rounded-full border flex items-center gap-1 ${status.className}`}
                  >
                    {p.status === "connected" && <CheckCircle className="w-3 h-3" />}
                    {status.label}
                  </span>
                </div>

                <div className="flex items-start gap-1.5 text-[11px]">
                  {p.can_publish ? (
                    <ShieldCheck className="w-3.5 h-3.5 shrink-0 mt-0.5 text-emerald-400" />
                  ) : (
                    <ShieldAlert className="w-3.5 h-3.5 shrink-0 mt-0.5 text-slate-500" />
                  )}
                  <div className="min-w-0">
                    <span className={p.can_publish ? "text-emerald-300" : "text-slate-400"}>
                      {p.can_publish ? "Publish permission granted" : "Publish permission not granted"}
                    </span>
                    <p className="text-[10px] text-slate-500 font-mono break-all">
                      Required: {p.publish_scopes.join(", ")}
                    </p>
                  </div>
                </div>

                {p.blocked_reason && (
                  <p className="text-[11px] text-amber-300 flex items-start gap-1.5">
                    <AlertCircle className="w-3.5 h-3.5 shrink-0 mt-0.5" />
                    <span className="break-words min-w-0">{p.blocked_reason}</span>
                  </p>
                )}

                <div className="space-y-1.5">
                  <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">
                    Before you can connect
                  </div>
                  <ul className="space-y-1 text-[11px] text-slate-400 list-disc pl-4">
                    {p.prerequisites.map((item) => (
                      <li key={item}>{item}</li>
                    ))}
                    <li>
                      App credentials in <span className="font-mono">.env</span>:{" "}
                      {p.app_configured ? (
                        <span className="text-emerald-300">configured</span>
                      ) : (
                        <span className="font-mono text-amber-300">{p.missing_env.join(", ")} missing</span>
                      )}
                    </li>
                    {p.redirect_uri && (
                      <li>
                        Redirect URI to register: <span className="font-mono text-slate-300 break-all">{p.redirect_uri}</span>
                      </li>
                    )}
                  </ul>
                  <a
                    href={p.docs_url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex items-center gap-1 text-[11px] text-purple-300 hover:text-purple-200"
                  >
                    Official documentation <ExternalLink className="w-3 h-3" />
                  </a>
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  {p.status === "expired" && (
                    <button
                      onClick={() => connect(p, "profile")}
                      disabled={!p.can_connect || busy === p.id}
                      data-testid={`social-${p.id}-reconnect`}
                      className="px-3 py-1.5 rounded-lg glow-btn-purple text-[11px] font-bold uppercase tracking-wide flex items-center gap-1.5 disabled:opacity-60"
                    >
                      <RefreshCw className="w-3.5 h-3.5" /> Reconnect
                    </button>
                  )}
                  {!connected && (
                    <button
                      onClick={() => connect(p, "profile")}
                      disabled={!p.can_connect || busy === p.id}
                      data-testid={`social-${p.id}-connect`}
                      className="px-3 py-1.5 rounded-lg glow-btn-purple text-[11px] font-bold uppercase tracking-wide flex items-center gap-1.5 disabled:opacity-60"
                    >
                      {busy === p.id ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Link2 className="w-3.5 h-3.5" />}
                      Connect Account
                    </button>
                  )}
                  {p.status === "connected" && !p.can_publish && (
                    <button
                      onClick={() => connect(p, "publish")}
                      disabled={!p.can_connect || busy === p.id}
                      data-testid={`social-${p.id}-grant-publish`}
                      className="px-3 py-1.5 rounded-lg glow-btn-purple text-[11px] font-bold uppercase tracking-wide flex items-center gap-1.5 disabled:opacity-60"
                    >
                      <ShieldCheck className="w-3.5 h-3.5" /> Grant Publish Permission
                    </button>
                  )}
                  {connected && (
                    <button
                      onClick={() => disconnect(p)}
                      disabled={busy === p.id}
                      data-testid={`social-${p.id}-disconnect`}
                      className="px-3 py-1.5 rounded-lg bg-white/[0.06] hover:bg-white/[0.12] border border-white/[0.08] text-[11px] font-semibold text-slate-200 flex items-center gap-1.5 disabled:opacity-40"
                    >
                      <Unplug className="w-3.5 h-3.5" /> Disconnect
                    </button>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      </main>
    </div>
  );
}
