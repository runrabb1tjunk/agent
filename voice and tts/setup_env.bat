@echo off
uv venv .venv --python 3.12 --prompt whisper
uv pip install --python .venv\Scripts\python.exe torch --index-url https://download.pytorch.org/whl/cu121
uv pip install --python .venv\Scripts\python.exe mss pyautogui pyperclip requests pillow numpy sounddevice fastapi pydantic uvicorn faster-whisper nvidia-cublas-cu12 nvidia-cudnn-cu12
pause
