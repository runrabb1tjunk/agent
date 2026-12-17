import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# Strictly forbid HuggingFace / faster-whisper from accessing the network at startup
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"

import numpy as np
import requests
import sounddevice as sd
from faster_whisper import WhisperModel

# Add folders with CUDA DLLs from the virtual environment
venv_nvidia = os.path.join(sys.prefix, "Lib", "site-packages", "nvidia")
for sub in ("cublas", "cudnn"):
    bin_dir = os.path.join(venv_nvidia, sub, "bin")
    if os.path.isdir(bin_dir):
        os.add_dll_directory(bin_dir)
        os.environ["PATH"] = bin_dir + os.pathsep + os.environ["PATH"]

HOST = "127.0.0.1"
PORT = 8095

TTS_BASE_URL = "http://127.0.0.1:8090"
WHISPER_MODEL = r"E:\whisper\faster-whisper"
SAMPLE_RATE = 16000
SILENCE_THRESHOLD = 0.025
SILENCE_DURATION = 0.5

print("[VOICE_SERVER] Loading faster-whisper (CUDA)...")
stt_model = WhisperModel(
    WHISPER_MODEL,
    device="cuda",
    compute_type="int8",
    local_files_only=True,
)

http_session = requests.Session()
http_session.proxies = {"http": None, "https": None}
mic_lock = threading.Lock()


def is_tts_speaking() -> bool:
    try:
        resp = http_session.get(f"{TTS_BASE_URL}/status", timeout=0.2)
        if resp.status_code == 200:
            return bool(resp.json().get("speaking", False))
    except Exception:
        pass
    return False


def record_phrase() -> np.ndarray:
    if is_tts_speaking():
        print("\n[Microphone paused — AI is speaking...]", end="", flush=True)
        while is_tts_speaking():
            time.sleep(0.05)

    print("\n[Microphone] Speak...")
    audio_chunks = []
    speaking = False
    silence_start = None

    with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32") as stream:
        while True:
            chunk, _ = stream.read(int(SAMPLE_RATE * 0.1))

            if is_tts_speaking():
                audio_chunks.clear()
                speaking = False
                silence_start = None
                continue

            volume = float(np.sqrt(np.mean(chunk ** 2)))

            if volume > SILENCE_THRESHOLD:
                if not speaking:
                    print("[Recording...]", end=" ", flush=True)
                    speaking = True
                silence_start = None
                audio_chunks.append(chunk.copy())
            elif speaking:
                audio_chunks.append(chunk.copy())
                if silence_start is None:
                    silence_start = time.time()
                elif time.time() - silence_start >= SILENCE_DURATION:
                    print("Done.")
                    break

    return np.concatenate(audio_chunks, axis=0).flatten()


def listen_once() -> str:
    with mic_lock:
        audio = record_phrase()
        t0 = time.time()

        segments, _ = stt_model.transcribe(
            audio,
            language="en",
            beam_size=1,
            best_of=1,
            temperature=0.0,
            condition_on_previous_text=False,
            without_timestamps=True,
            no_speech_threshold=0.6,
            log_prob_threshold=-1.0,
            compression_ratio_threshold=2.4,
            vad_filter=True,
            vad_parameters=dict(min_silence_duration_ms=400, speech_pad_ms=200),
        )

        text = " ".join(s.text.strip() for s in segments).strip()
        print(f"[Recognized in {time.time() - t0:.2f} s]: '{text}'")
        return text


class VoiceHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/health":
            self._send_json(200, {"status": "ok"})
            return

        if self.path == "/listen":
            try:
                text = listen_once()
                self._send_json(200, {"text": text})
            except Exception as e:
                self._send_json(500, {"error": str(e), "text": ""})
            return

        self._send_json(404, {"error": "not found"})

    def _send_json(self, code: int, payload: dict):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        return


if __name__ == "__main__":
    server = ThreadingHTTPServer((HOST, PORT), VoiceHandler)
    print(f"[VOICE_SERVER] Listening on http://{HOST}:{PORT} (GET /listen, GET /health). Ctrl+C to exit.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[VOICE_SERVER] Stopped.")
    finally:
        server.server_close()