import os
# Work around OpenMP conflict on Windows while keeping the GPU available
os.environ["KMP_DUPLICATE_LIB_OK"] = "TRUE"
os.environ["OMP_NUM_THREADS"] = "2"
os.environ["MKL_NUM_THREADS"] = "2"

import sys
import re
import time
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager

print("[1/4] Importing PyTorch...", flush=True)
import torch
torch.set_num_threads(2)

import numpy as np
import sounddevice as sd
from fastapi import FastAPI
from pydantic import BaseModel

# === SILERO SETTINGS ===
MODEL_FILE = r"E:\whisper\v5_6_ru.pt"
SPEAKER = "aidar"         # aidar, eugene, baya, kseniya, xenia
SAMPLE_RATE = 48000       # 48000, 24000, or 8000
SPEECH_SPEED = 1.25       # Speech speedup (1.0 = normal speed, 1.25 = 1.25x faster)
OUTPUT_DEVICE = "CABLE Input"  # Output device name substring (e.g. "CABLE Input") or None for default
ECHO_TAIL_SEC = 0.25      # Pause after speech to let echo decay
DEVICE = torch.device("cuda" if torch.cuda.is_available() else "cpu")

speech_queue = asyncio.Queue()
tts_executor = ThreadPoolExecutor(max_workers=1)
is_speaking = False
resolved_output_device: int | None = None


class SpeakRequest(BaseModel):
    text: str
    interrupt: bool = False
    speed: float | None = None


def resolve_output_device(device_hint: str | int | None) -> int | None:
    if device_hint is None or str(device_hint).strip() == "":
        return None
    if isinstance(device_hint, int):
        return device_hint

    hint = str(device_hint).strip().lower()
    devices = sd.query_devices()
    output_devices = []

    for idx, dev in enumerate(devices):
        max_out = dev.get("max_output_channels", 0)
        if max_out > 0:
            name = str(dev.get("name", ""))
            output_devices.append((idx, name))
            if hint in name.lower():
                return idx

    print(f"[Audio] Device '{device_hint}' not found, using default device.", flush=True)
    if output_devices:
        print("[Audio] Available outputs: " + ", ".join(f"{i}: {n}" for i, n in output_devices), flush=True)
    return None


def load_local_silero():
    if not os.path.isfile(MODEL_FILE):
        raise FileNotFoundError(f"File not found: {MODEL_FILE}")
    size_mb = os.path.getsize(MODEL_FILE) / (1024 * 1024)
    if size_mb < 50:
        raise RuntimeError(f"File {MODEL_FILE} is corrupted ({size_mb:.1f} MB). Expected ~139 MB.")

    dev_name = torch.cuda.get_device_name(0) if DEVICE.type == "cuda" else "CPU"
    print(f"[2/4] Loading {MODEL_FILE} ({size_mb:.1f} MB) onto {dev_name}...", flush=True)

    importer = torch.package.PackageImporter(MODEL_FILE)
    # Unpack into RAM first, then move to GPU — avoids hangs on Windows
    model = importer.load_pickle("tts_models", "model", map_location="cpu")
    model.to(DEVICE)
    return model


def digits_to_words(text: str) -> str:
    ones = ["", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"]
    teens = ["ten", "eleven", "twelve", "thirteen", "fourteen",
             "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"]
    tens = ["", "", "twenty", "thirty", "forty", "fifty",
            "sixty", "seventy", "eighty", "ninety"]

    def num_to_en(match):
        n = int(match.group(0))
        if n == 0:
            return "zero"
        if n >= 10000:
            return " ".join(ones[int(d)] if d != "0" else "zero" for d in str(n))
        parts = []
        if n >= 1000:
            t = n // 1000
            parts.append(f"{ones[t]} thousand")
            n %= 1000
        if n >= 100:
            parts.append(f"{ones[n // 100]} hundred")
            n %= 100
        if 10 <= n <= 19:
            parts.append(teens[n - 10])
        else:
            if n >= 20:
                parts.append(tens[n // 10])
                n %= 10
            if n > 0:
                parts.append(ones[n])
        return " ".join(parts)

    return re.sub(r"\b\d+\b", num_to_en, text)


def prepare_text(text: str) -> str:
    clean = re.sub(r"[*#`~_]", "", text)
    clean = clean.replace("&", " and ").replace("%", " percent ")
    clean = digits_to_words(clean)
    return clean.strip()


def apply_speed(audio: np.ndarray, speed: float) -> np.ndarray:
    if speed is None or abs(speed - 1.0) < 1e-3 or audio.size < 2:
        return audio
    speed = max(0.5, min(2.5, float(speed)))
    new_len = max(1, int(round(audio.shape[0] / speed)))
    old_idx = np.arange(audio.shape[0], dtype=np.float32)
    new_idx = np.linspace(0, audio.shape[0] - 1, new_len, dtype=np.float32)
    return np.interp(new_idx, old_idx, audio).astype(audio.dtype)


def synthesize_sync(text: str, speed: float = SPEECH_SPEED) -> np.ndarray:
    with torch.inference_mode():
        audio = tts_model.apply_tts(
            text=text,
            speaker=SPEAKER,
            sample_rate=SAMPLE_RATE,
            put_accent=True,
            put_yo=True,
        )
    # Move the resulting tensor from GPU to RAM for sounddevice
    wav = audio.detach().cpu().numpy()
    return apply_speed(wav, speed)


def play_audio_blocking(audio: np.ndarray, sample_rate: int, device: int | None):
    if device is not None:
        sd.play(audio, sample_rate, device=device)
    else:
        sd.play(audio, sample_rate)
    sd.wait()


resolved_output_device = resolve_output_device(OUTPUT_DEVICE)
tts_model = load_local_silero()
print("[3/4] Warming up synthesizer CUDA kernels...", flush=True)
synthesize_sync("System ready.", speed=SPEECH_SPEED)
if DEVICE.type == "cuda":
    torch.cuda.synchronize()

out_label = (
    f"#{resolved_output_device} ({sd.query_devices(resolved_output_device)['name']})"
    if resolved_output_device is not None
    else "default"
)
print(
    f"[4/4] Ready! Voice: {SPEAKER} on {DEVICE}, speed: {SPEECH_SPEED}x, output: {out_label} (port 8090)",
    flush=True,
)


async def tts_worker():
    global is_speaking
    loop = asyncio.get_running_loop()

    while True:
        text, req_speed = await speech_queue.get()
        is_speaking = True
        clean_text = prepare_text(text)
        eff_speed = req_speed if req_speed is not None else SPEECH_SPEED

        try:
            if clean_text and re.search(r"[a-zA-Z]", clean_text):
                t0 = time.time()
                audio = await loop.run_in_executor(
                    tts_executor, lambda: synthesize_sync(clean_text, speed=eff_speed)
                )
                print(
                    f"[Silero {eff_speed}x] Synthesized in {(time.time() - t0) * 1000:.0f} ms: '{clean_text}'",
                    flush=True,
                )

                await loop.run_in_executor(
                    tts_executor,
                    lambda: play_audio_blocking(audio, SAMPLE_RATE, resolved_output_device),
                )
        except Exception as e:
            print(f"[Silero Error]: {e}", flush=True)
        finally:
            speech_queue.task_done()
            if speech_queue.empty():
                await asyncio.sleep(ECHO_TAIL_SEC)
                if speech_queue.empty():
                    is_speaking = False


@asynccontextmanager
async def lifespan(app: FastAPI):
    worker_task = asyncio.create_task(tts_worker())
    yield
    worker_task.cancel()
    tts_executor.shutdown(wait=False)


app = FastAPI(lifespan=lifespan)


@app.get("/status")
async def status():
    return {"speaking": is_speaking or not speech_queue.empty()}


@app.post("/")
@app.post("/speak")
async def speak(req: SpeakRequest):
    global is_speaking
    if req.interrupt:
        while not speech_queue.empty():
            speech_queue.get_nowait()
            speech_queue.task_done()
        sd.stop()

    is_speaking = True
    await speech_queue.put((req.text, req.speed))
    return {"status": "queued", "queue_size": speech_queue.qsize()}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8090, log_level="warning")