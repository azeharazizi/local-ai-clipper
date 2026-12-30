import sys
import json


def main():
    if len(sys.argv) not in (4, 5):
        print("Usage: run_mlx_whisper.py <audio_path> <model_name> <output_json> [language|auto]", file=sys.stderr)
        sys.exit(1)
    audio_path, model_name, output_json = sys.argv[1:4]
    language = sys.argv[4] if len(sys.argv) == 5 else "auto"
    try:
        import mlx_whisper
    except ImportError as e:
        print(f"mlx-whisper not installed: {e}", file=sys.stderr)
        sys.exit(1)
    try:
        result = mlx_whisper.transcribe(
            audio_path,
            path_or_hf_repo=model_name,
            word_timestamps=True,
            # Forcing the language avoids accidental English/auto detection on Indonesian audio
            language=None if language == "auto" else language,
            # Each 30s window is decoded on its own: prevents repetition loops and timestamp drift
            condition_on_previous_text=False,
            # Skip long silent stretches where Whisper tends to hallucinate text
            hallucination_silence_threshold=2.0,
            verbose=None,
        )
        with open(output_json, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False)
    except Exception as e:
        print(f"mlx-whisper transcription error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
