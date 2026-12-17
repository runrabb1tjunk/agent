# F:/cloud_agent Scripts & Setup Summary

This document provides an overview of the Python scripts located in `F:/cloud_agent` (excluding the `_` directory) and the `voice and tts` subfolder, along with instructions on how the environment and dependencies are set up.

---

## 1. Core Scripts (`F:/cloud_agent`)

### 1. `session.py` (Core Session Manager & Server)
- **Purpose**: Acts as the central core and server orchestrator for the entire system wrapper, coordinating background tasks, screen monitoring, and agent interactions.
- **Key Features**:
  - Implements `ScreenWatcher` and background task runners (`start_game_task`, `stop_game_task`, `get_game_status`).
  - Manages screenshot capture cycles, LLM response parsing (`extract_json`, `extract_reply_text`), and action execution.
  - Coordinates multi-threaded session states and request/response queues, serving as the backbone for the other components.

### 2. `cloudflare_agent.py`
- **Purpose**: Autonomous vision-based agent script designed to interact with browser/desktop environments protected or related to Cloudflare or similar interfaces.
- **Key Features**:
  - Captures screenshots (`mss`, `pyautogui`) and encodes them for LLM analysis.
  - Parses structured JSON actions and executes mouse/keyboard commands.
  - Monitors for user interruption (Esc key).

### 3. `game.py`
- **Purpose**: Game automation and wrapper script with low-level Windows input control and local HTTP server capabilities.
- **Key Features**:
  - Utilizes Windows `ctypes` (`SendInput`, window enumeration) for precise window focusing, scancode input emission, and relative mouse movement.
  - Captures and streams/encodes game window frames.
  - Implements an HTTP server (`ThreadingHTTPServer`) to handle control requests and interface communications.

---

## 2. Voice & TTS Scripts (`F:/cloud_agent/voice and tts`)

### 1. `silero_tts_server.py`
- **Purpose**: Local Text-to-Speech (TTS) server utilizing Silero models via PyTorch.
- **Key Features**:
  - Sets up environment variables (`KMP_DUPLICATE_LIB_OK`, thread limits) for PyTorch stability on Windows.
  - Provides speech synthesis endpoints/processing for generating audio responses.

### 2. `voice_recognition.py`
- **Purpose**: Speech-to-Text (STT) and voice recognition service using `faster_whisper` and microphone input (`sounddevice`).
- **Key Features**:
  - Configured for offline operation (`HF_HUB_OFFLINE`, `TRANSFORMERS_OFFLINE`).
  - Captures microphone audio streams and transcribes speech locally in real-time.

---

## 3. Installation & Environment Setup

This project uses a mixed environment setup: the core session manager runs on the **system Python**, while the Voice & TTS services are isolated and run via **`uv`**.

### A. Installing `uv` (Fast Python Package Installer & Runner)
If `uv` is not installed or needs to be reinstalled on Windows, it can be installed via PowerShell:
```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```
*(Or via pip: `pip install uv`)*

### B. Setting Up & Running Voice / TTS (`uv` environment)
The scripts inside `voice and tts` (like `silero_tts_server.py` and `voice_recognition.py`) utilize `uv` to manage dependencies (such as PyTorch, faster-whisper, sounddevice, etc.) and run in isolated virtual environments automatically created/managed by `uv run`.

To run the TTS server using `uv`:
```powershell
cd "F:/cloud_agent/voice and tts"
uv run silero_tts_server.py
```

To run voice recognition:
```powershell
cd "F:/cloud_agent/voice and tts"
uv run voice_recognition.py
```

### C. Setting Up & Running Core Agents (`session.py` / System Python)
The core automation scripts (`session.py`, `cloudflare_agent.py`, `game.py`) rely on the **global/system Python installation** and its installed packages (such as `mss`, `pyautogui`, requests, etc.).

To run the core session server using the system Python:
```powershell
cd "F:/cloud_agent"
python session.py
```
