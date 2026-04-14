#!/usr/bin/env python3
"""Quick hardware test: Gemma 4 + microphone."""
import json, urllib.request, subprocess, sys

print("=== Testing Gemma 4 E2B ===")
try:
    req = urllib.request.Request(
        "http://localhost:11434/api/generate",
        json.dumps({
            "model": "gemma4:e2b",
            "prompt": "Fix this transcription: hello wrold how are you todey",
            "stream": False,
            "options": {"num_predict": 30},
        }).encode(),
        {"Content-Type": "application/json"},
    )
    resp = urllib.request.urlopen(req, timeout=120)
    data = json.loads(resp.read())
    print(f"  Response: {data['response']}")
    ms = data.get("total_duration", 0) / 1e6
    print(f"  Time: {ms:.0f}ms")
    print("  Gemma: OK")
except Exception as e:
    print(f"  Gemma FAILED: {e}")

print()
print("=== Testing Microphone (3 second recording) ===")
try:
    subprocess.run(
        ["arecord", "-d", "3", "-f", "cd", "-t", "wav",
         "-r", "16000", "-c", "1", "/tmp/mic_test.wav"],
        check=True, capture_output=True, timeout=10)
    import os
    size = os.path.getsize("/tmp/mic_test.wav")
    print(f"  Recorded: {size} bytes ({size/1024:.0f} KB)")
    if size > 1000:
        print("  Mic: OK")
    else:
        print("  Mic: WARNING - file too small, check mic input")
    os.unlink("/tmp/mic_test.wav")
except Exception as e:
    print(f"  Mic FAILED: {e}")

print()
print("=== Testing Whisper STT ===")
try:
    from faster_whisper import WhisperModel
    import wave, struct
    # Generate a short silent WAV to test model loads
    with wave.open("/tmp/whisper_test.wav", "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(struct.pack("<" + "h" * 16000, *([0] * 16000)))
    model = WhisperModel("base.en", device="cpu", compute_type="int8",
                         download_root="/opt/voice-keyboard/models/huggingface")
    segments, info = model.transcribe("/tmp/whisper_test.wav", language="en")
    list(segments)
    os.unlink("/tmp/whisper_test.wav")
    print("  Whisper model loaded and ran OK")
except Exception as e:
    print(f"  Whisper FAILED: {e}")
