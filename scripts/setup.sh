#!/bin/bash
set -e

echo "============================================="
echo "  Setting up LOCAL AI CLIPPER (Apple Silicon)"
echo "============================================="

# Ensure virtual environment
if [ ! -d "venv" ]; then
    echo "Creating Python virtual environment..."
    python3 -m venv venv
fi

echo "Installing Python backend dependencies..."
./venv/bin/pip install --upgrade pip
./venv/bin/pip install -r apps/api/requirements.txt

# Face models for active-speaker tracking (small, CPU-only)
MODELS_DIR="core/face_tracking/models"
mkdir -p "$MODELS_DIR"
if [ ! -f "$MODELS_DIR/face_detection_yunet_2023mar.onnx" ]; then
    echo "Downloading YuNet face detector..."
    curl -sL -o "$MODELS_DIR/face_detection_yunet_2023mar.onnx" \
        "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx"
fi
if [ ! -f "$MODELS_DIR/face_landmarker.task" ]; then
    echo "Downloading MediaPipe face landmarker..."
    curl -sL -o "$MODELS_DIR/face_landmarker.task" \
        "https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task"
fi

echo "Installing Next.js frontend dependencies..."
cd apps/web && npm install && cd ../..

if [ ! -f ".env" ]; then
    echo "Creating .env from .env.example..."
    cp .env.example .env
fi

echo "Setup completed successfully!"
