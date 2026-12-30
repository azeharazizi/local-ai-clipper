import type { Metadata } from "next";
import React from "react";
import "./globals.css";

export const metadata: Metadata = {
  title: "AI CLIPPER — AI-Powered Viral Short-Form Video Clipper",
  description: "Production-grade AI Video Clipper optimized for Apple Silicon macOS. Transform long videos into high-potential viral shorts.",
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="en">
      <body className="antialiased">{children}</body>
    </html>
  );
}
