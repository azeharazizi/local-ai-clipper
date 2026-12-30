#!/bin/bash
set -e

echo "Building Local AI Clipper for Production..."

# Build Next.js application
cd apps/web
npm run build
cd ../..

echo "Production build completed successfully!"
