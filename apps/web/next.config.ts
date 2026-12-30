import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  experimental: {
    // Uploads and FFmpeg exports proxied to the local API can exceed the default 30s proxy timeout
    proxyTimeout: 10 * 60 * 1000,
  },
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
  async rewrites() {
    return [
      {
        source: "/api/:path*",
        destination: "http://127.0.0.1:8000/api/:path*",
      },
    ];
  },
};

export default nextConfig;
