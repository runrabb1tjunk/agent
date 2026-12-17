import base64
import ctypes
import io
import json
import os
import re
import threading
import time
from ctypes import wintypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import mss
import pyautogui
import requests
from PIL import Image

CLOUDFLARE_ACCOUNT_ID = os.getenv("CLOUDFLARE_ACCOUNT_ID", "e017d3ffce03c77a1da568f9ba74f6b4")
CLOUDFLARE_API_TOKEN = os.getenv("CLOUDFLARE_API_TOKEN", "cfut_oO47sh9kjZrEltoznIyAprrfTrd54N1GM63bBPka7d62d4c7")

MODEL = "@cf/google/gemma-4-26b-a4b-it"
API_URL = f"https://api.cloudflare.com/client/v4/accounts/{CLOUDFLARE_ACCOUNT_ID}/ai/run/{MODEL}"

HOST = "127.0.0.1"
PORT = 8096

MAX_IMG_WIDTH = 768
PRIMARY_MONITOR = 1

pyautogui.FAILSAFE = True
pyautogui.PAUSE = 0.01

GAME_SYSTEM_PROMPT = """You control a character in a 3D game on a Windows PC based on screen frames.
You have two main tools for controlling the character:
1. Camera ("look"): {"action": "look", "dx": 400, "dy": 0} — turn view (dx > 0 right, dx < 0 left; dy down/up).
2. Movement ("hold_key"): {"action": "hold_key", "key": "w", "seconds": 0.6} — hold a movement key ("w" forward, "s" back, "a" left, "d" right).

Rules:
- To approach an object/passage/target or move forward/sideways — always use "hold_key" with "w", "a", "s", or "d".
- Do not just turn the camera ("look") if you actually need to move in space.
- Do not repeat the same action many times in a row without results — change keys, turn the camera, or press an action ("press": "e" / "space" / "shift").
- Do not send "done" until the goal is clearly achieved on the frame.

Respond ONLY with valid JSON without explanations or markdown:
{"action": "hold_key", "key": "w", "seconds": 0.6}
{"action": "hold_key", "key": "d", "seconds": 0.4}
{"action": "look", "dx": 450, "dy": 0}
{"action": "press", "key": "space"}
{"action": "click", "x": 500, "y": 500, "button": "left"}
{"action": "wait", "seconds": 0.4}
{"action": "done"}"""

# === WIN32 SENDINPUT (SCAN CODE + VIRTUAL KEY FOR WASD AND GAMES) ===
user32 = ctypes.windll.user32

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008

MAPVK_VSC_TO_VK = 1

SCAN_CODES = {
    "esc": (0x01, False),
    "escape": (0x01, False),
    "1": (0x02, False),
    "2": (0x03, False),
    "3": (0x04, False),
    "4": (0x05, False),
    "5": (0x06, False),
    "6": (0x07, False),
    "7": (0x08, False),
    "8": (0x09, False),
    "9": (0x0A, False),
    "0": (0x0B, False),
    "tab": (0x0F, False),
    "q": (0x10, False),
    "w": (0x11, False),
    "e": (0x12, False),
    "r": (0x13, False),
    "t": (0x14, False),
    "y": (0x15, False),
    "u": (0x16, False),
    "i": (0x17, False),
    "o": (0x18, False),
    "p": (0x19, False),
    "enter": (0x1C, False),
    "return": (0x1C, False),
    "ctrl": (0x1D, False),
    "lctrl": (0x1D, False),
    "a": (0x1E, False),
    "s": (0x1F, False),
    "d": (0x20, False),
    "f": (0x21, False),
    "g": (0x22, False),
    "h": (0x23, False),
    "j": (0x24, False),
    "k": (0x25, False),
    "l": (0x26, False),
    "shift": (0x2A, False),
    "lshift": (0x2A, False),
    "z": (0x2C, False),
    "x": (0x2D, False),
    "c": (0x2E, False),
    "v": (0x2F, False),
    "b": (0x30, False),
    "n": (0x31, False),
    "m": (0x32, False),
    "alt": (0x38, False),
    "lalt": (0x38, False),
    "space": (0x39, False),
    "up": (0x48, True),
    "left": (0x4B, True),
    "right": (0x4D, True),
    "down": (0x50, True),
}


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_ulonglong),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_ulonglong),
    ]


class _INPUTunion(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _fields_ = [
        ("type", wintypes.DWORD),
        ("union", _INPUTunion),
    ]


def _send_scancode(key_name: str, key_up: bool = False):
    entry = SCAN_CODES.get(key_name.lower().strip())
    if entry is None:
        if key_up:
            pyautogui.keyUp(key_name)
        else:
            pyautogui.keyDown(key_name)
        return

    scan, is_ext = entry
    vk = user32.MapVirtualKeyW(scan, MAPVK_VSC_TO_VK)
    flags = KEYEVENTF_SCANCODE
    if is_ext:
        flags |= KEYEVENTF_EXTENDEDKEY
    if key_up:
        flags |= KEYEVENTF_KEYUP

    inp = INPUT(
        type=INPUT_KEYBOARD,
        union=_INPUTunion(
            ki=KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)
        ),
    )
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(inp))


def _move_mouse_relative(dx: int, dy: int, steps: int = 10, step_delay: float = 0.01):
    """Smoothly moves the mouse relative to the current position via SendInput (for in-game camera)."""
    dx = max(-1600, min(1600, int(dx)))
    dy = max(-1200, min(1200, int(dy)))
    if dx == 0 and dy == 0:
        return

    step_x = dx / steps
    step_y = dy / steps
    acc_x = 0.0
    acc_y = 0.0

    for _ in range(steps):
        acc_x += step_x
        acc_y += step_y
        ix = int(round(acc_x))
        iy = int(round(acc_y))
        acc_x -= ix
        acc_y -= iy

        if ix != 0 or iy != 0:
            inp = INPUT(
                type=INPUT_MOUSE,
                union=_INPUTunion(
                    mi=MOUSEINPUT(
                        dx=ix,
                        dy=iy,
                        mouseData=0,
                        dwFlags=MOUSEEVENTF_MOVE,
                        time=0,
                        dwExtraInfo=0,
                    )
                ),
            )
            user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(inp))
        time.sleep(step_delay)


_held_keys: set[str] = set()
_held_mouse: set[str] = set()
_input_lock = threading.Lock()


def release_all_inputs():
    """Safely releases all held keys and mouse buttons."""
    with _input_lock:
        for k in list(_held_keys):
            try:
                _send_scancode(k, key_up=True)
            except Exception:
                pass
            _held_keys.discard(k)

        for btn in list(_held_mouse):
            try:
                pyautogui.mouseUp(button=btn)
            except Exception:
                pass
            _held_mouse.discard(btn)


def find_game_window(title_substr: str | None) -> tuple[int | None, tuple[int, int, int, int] | None]:
    """Returns (hwnd, (left, top, width, height)) of a visible game window matching the title substring."""
    if not title_substr:
        return None, None
    target = title_substr.lower().strip()
    if not target:
        return None, None

    found_hwnd = None
    found_rect = None

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def enum_cb(hwnd, _lparam):
        nonlocal found_hwnd, found_rect
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        if target in buf.value.lower():
            rect = wintypes.RECT()
            if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                w = rect.right - rect.left
                h = rect.bottom - rect.top
                if w > 100 and h > 100:
                    found_hwnd = hwnd
                    found_rect = (rect.left, rect.top, w, h)
                    return False
        return True

    user32.EnumWindows(enum_cb, 0)
    return found_hwnd, found_rect


def ensure_window_focused(hwnd: int | None):
    if not hwnd:
        return
    try:
        if user32.GetForegroundWindow() != hwnd:
            user32.SetForegroundWindow(hwnd)
            time.sleep(0.05)
    except Exception:
        pass


def grab_game_frame_uri(sct: mss.MSS, window_title: str | None) -> tuple[str, int | None, tuple[int, int, int, int]]:
    hwnd, rect = find_game_window(window_title)
    if rect is not None:
        left, top, w, h = rect
        monitor_box = {"left": left, "top": top, "width": w, "height": h}
    else:
        mon = sct.monitors[PRIMARY_MONITOR]
        monitor_box = {
            "left": mon["left"],
            "top": mon["top"],
            "width": mon["width"],
            "height": mon["height"],
        }
        rect = (mon["left"], mon["top"], mon["width"], mon["height"])

    raw = sct.grab(monitor_box)
    img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")

    if img.width > MAX_IMG_WIDTH:
        ratio = MAX_IMG_WIDTH / img.width
        new_size = (MAX_IMG_WIDTH, max(1, int(img.height * ratio)))
        img = img.resize(new_size, Image.Resampling.BILINEAR)

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=60)
    b64 = base64.b64encode(buf.getvalue()).decode("utf-8")
    return f"data:image/jpeg;base64,{b64}", hwnd, rect


def extract_reply_text(resp: dict) -> str:
    result = resp.get("result", {})
    if isinstance(result, dict):
        if result.get("response"):
            return str(result["response"]).strip()
        choices = result.get("choices")
        if isinstance(choices, list) and choices:
            first_choice = next(iter(choices))
            msg = first_choice.get("message", {})
            content = msg.get("content")
            if content:
                return str(content).strip()
            reasoning = msg.get("reasoning_content") or msg.get("reasoning")
            if reasoning:
                return str(reasoning).strip()
    raise ValueError(f"Empty response from model: {resp}")


def extract_json(text: str) -> dict:
    matches = re.findall(r"\{[^{}]*\}", text, re.DOTALL)
    if not matches:
        raise ValueError(f"JSON not found in response: {text}")
    return json.loads(matches[-1])


def to_game_xy(norm_x, norm_y, rect: tuple[int, int, int, int]) -> tuple[int, int]:
    left, top, w, h = rect
    x = left + int(float(norm_x) / 1000 * w)
    y = top + int(float(norm_y) / 1000 * h)
    x = max(left + 3, min(left + w - 4, x))
    y = max(top + 3, min(top + h - 4, y))
    return x, y


def execute_game_action(cmd: dict, hwnd: int | None, rect: tuple[int, int, int, int]):
    act = str(cmd.get("action", "")).lower().strip()
    ensure_window_focused(hwnd)

    if act == "look":
        dx = int(float(cmd.get("dx", 0)))
        dy = int(float(cmd.get("dy", 0)))
        with _input_lock:
            _move_mouse_relative(dx, dy)

    elif act == "move":
        x, y = to_game_xy(cmd.get("x", 500), cmd.get("y", 500), rect)
        pyautogui.moveTo(x, y, duration=0.02)

    elif act == "click":
        btn = str(cmd.get("button", "left")).lower()
        if btn not in ("left", "right", "middle"):
            btn = "left"
        if "x" in cmd and "y" in cmd:
            x, y = to_game_xy(cmd.get("x", 500), cmd.get("y", 500), rect)
            pyautogui.moveTo(x, y, duration=0.02)
        pyautogui.click(button=btn)

    elif act == "mouse_down":
        btn = str(cmd.get("button", "left")).lower()
        if btn not in ("left", "right", "middle"):
            btn = "left"
        with _input_lock:
            pyautogui.mouseDown(button=btn)
            _held_mouse.add(btn)

    elif act == "mouse_up":
        btn = str(cmd.get("button", "left")).lower()
        if btn not in ("left", "right", "middle"):
            btn = "left"
        with _input_lock:
            try:
                pyautogui.mouseUp(button=btn)
            finally:
                _held_mouse.discard(btn)

    elif act == "press":
        key = str(cmd.get("key", "")).lower().strip()
        if key and key not in ("esc", "escape"):
            print(f"[INPUT] press '{key}'")
            with _input_lock:
                _send_scancode(key, key_up=False)
                _held_keys.add(key)
            time.sleep(0.08)
            with _input_lock:
                try:
                    _send_scancode(key, key_up=True)
                finally:
                    _held_keys.discard(key)

    elif act == "hold_key":
        key = str(cmd.get("key", "")).lower().strip()
        sec = float(cmd.get("seconds", 0.5))
        sec = max(0.15, min(1.5, sec))
        if key and key not in ("esc", "escape"):
            print(f"[INPUT] hold_key '{key}' for {sec:.2f}s")
            with _input_lock:
                _send_scancode(key, key_up=False)
                _held_keys.add(key)
            try:
                time.sleep(sec)
            finally:
                with _input_lock:
                    try:
                        _send_scancode(key, key_up=True)
                    finally:
                        _held_keys.discard(key)

    elif act == "wait":
        sec = float(cmd.get("seconds", 0.4))
        sec = max(0.05, min(2.5, sec))
        time.sleep(sec)


def _repeat_hint(history: list[str]) -> str:
    if len(history) < 2:
        return ""
    last_two = history[-2:]
    if last_two[0] == last_two[1]:
        return (
            f"\nWARNING: action {last_two[0]} was repeated twice in a row. "
            "Do not repeat it again — choose a different action."
        )
    return ""


class GameController:
    def __init__(self):
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.running = False
        self.goal = ""
        self.window_title = ""
        self.step = 0
        self.max_steps = 80
        self.status = "idle"
        self.last_result = ""

    def start(self, goal: str, window_title: str = "", max_steps: int = 80) -> tuple[bool, str]:
        with self.lock:
            if self.running:
                return False, f"a game task is already running: {self.goal}"
            self.stop_event.clear()
            self.running = True
            self.goal = goal
            self.window_title = window_title
            self.step = 0
            self.max_steps = max_steps
            self.status = f"playing: {goal}"
            self.thread = threading.Thread(
                target=self._loop,
                args=(goal, window_title, max_steps),
                daemon=True,
            )
            self.thread.start()
            return True, "started"

    def stop(self) -> str:
        with self.lock:
            if not self.running:
                release_all_inputs()
                return "game agent is not currently running"
            self.stop_event.set()
            self.status = f"stopping: {self.goal}"
        release_all_inputs()
        return f"stopping game: {self.goal}"

    def get_status(self) -> dict:
        with self.lock:
            return {
                "running": self.running,
                "goal": self.goal,
                "window_title": self.window_title,
                "step": self.step,
                "max_steps": self.max_steps,
                "status": self.status,
                "last_result": self.last_result,
            }

    def _finish(self, msg: str):
        release_all_inputs()
        with self.lock:
            self.running = False
            self.last_result = msg
            self.status = msg

    def _loop(self, goal: str, window_title: str, max_steps: int):
        history = []
        http = requests.Session()
        http.headers.update({
            "Authorization": f"Bearer {CLOUDFLARE_API_TOKEN}",
            "Content-Type": "application/json",
        })

        print(f"\n[GAME_AGENT] Start: '{goal}' | Window: '{window_title or 'full screen'}'")
        try:
            with mss.MSS() as sct:
                for step in range(1, max_steps + 1):
                    if self.stop_event.is_set():
                        print("[GAME_AGENT] Stopped by request.")
                        self._finish(f"stopped at step {step}: {goal}")
                        return

                    with self.lock:
                        self.step = step
                        self.status = f"playing: {goal} (step {step}/{max_steps})"

                    frame_uri, hwnd, rect = grab_game_frame_uri(sct, window_title)
                    user_prompt = (
                        f"Goal: {goal}\nStep: {step}/{max_steps}\n"
                        f"Recent actions: {history[-6:]}{_repeat_hint(history)}"
                    )
                    body = {
                        "messages": [
                            {"role": "system", "content": GAME_SYSTEM_PROMPT},
                            {
                                "role": "user",
                                "content": [
                                    {"type": "text", "text": user_prompt},
                                    {"type": "image_url", "image_url": {"url": frame_uri}},
                                ],
                            },
                        ],
                        "temperature": 0.25,
                        "max_tokens": 200,
                        "chat_template_kwargs": {"thinking": False, "enable_thinking": False},
                    }

                    try:
                        r = http.post(API_URL, json=body, timeout=25)
                        r.raise_for_status()
                        resp = r.json()
                        reply = extract_reply_text(resp)
                        cmd = extract_json(reply)
                    except Exception as e:
                        print(f"[GAME_AGENT step {step}] Error/parse: {e}")
                        history.append(f"err:{e}")
                        time.sleep(0.3)
                        continue

                    if self.stop_event.is_set():
                        self._finish(f"stopped at step {step}: {goal}")
                        return

                    print(f"[GAME_AGENT step {step}/{max_steps}] {cmd}")
                    if cmd.get("action") == "done":
                        self._finish(f"completed: {goal}")
                        return

                    try:
                        execute_game_action(cmd, hwnd, rect)
                        history.append(json.dumps(cmd, ensure_ascii=False))
                    except Exception as e:
                        print(f"[GAME_AGENT step {step}] Action error: {e}")
                        history.append(f"fail:{e}")

            self._finish(f"reached limit of {max_steps} steps: {goal}")
        except pyautogui.FailSafeException:
            print("[GAME_AGENT] FailSafe triggered (mouse in corner).")
            self._finish(f"stopped by FailSafe: {goal}")
        finally:
            release_all_inputs()
            http.close()


controller = GameController()


class GameHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/health":
            self._send_json(200, {"status": "ok"})
        elif self.path == "/status":
            self._send_json(200, controller.get_status())
        else:
            self._send_json(404, {"error": "not found"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            data = json.loads(raw.decode("utf-8")) if raw else {}
        except Exception:
            data = {}

        if self.path == "/play":
            goal = str(data.get("goal", "")).strip()
            window_title = str(data.get("window_title", "")).strip()
            max_steps = int(data.get("max_steps", 80))
            if not goal:
                self._send_json(400, {"ok": False, "error": "goal is required"})
                return
            ok, msg = controller.start(goal=goal, window_title=window_title, max_steps=max_steps)
            self._send_json(200 if ok else 409, {"ok": ok, "message": msg})

        elif self.path == "/stop":
            msg = controller.stop()
            self._send_json(200, {"ok": True, "message": msg})

        else:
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
    server = ThreadingHTTPServer((HOST, PORT), GameHandler)
    print(f"[GAME_AGENT] Listening on http://{HOST}:{PORT} (POST /play, POST /stop, GET /status). Ctrl+C to exit.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[GAME_AGENT] Stopping...")
    finally:
        controller.stop()
        release_all_inputs()
        server.server_close()