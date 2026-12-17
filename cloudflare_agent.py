import base64
import ctypes
import io
import json
import os
import re
import time
import mss
import pyautogui
import pyperclip
import requests
from PIL import Image

CLOUDFLARE_ACCOUNT_ID = os.getenv("CLOUDFLARE_ACCOUNT_ID", "e017d3ffce03c77a1da568f9ba74f6b4")
CLOUDFLARE_API_TOKEN = os.getenv("CLOUDFLARE_API_TOKEN", "cfut_oO47sh9kjZrEltoznIyAprrfTrd54N1GM63bBPka7d62d4c7")

MODEL = "@cf/google/gemma-4-26b-a4b-it"
SCHEME = "https"
HOST = ".".join(["api", "cloudflare", "com"])
PATH = f"/client/v4/accounts/{CLOUDFLARE_ACCOUNT_ID}/ai/run/{MODEL}"
API_URL = f"{SCHEME}://{HOST}{PATH}"

MAX_IMG_WIDTH = 1024
PRIMARY_MONITOR = 1

pyautogui.FAILSAFE = True
pyautogui.PAUSE = 0.02

SCREEN_W, SCREEN_H = pyautogui.size()

SYSTEM_PROMPT = """You control a Windows PC. Based on the screenshot, choose ONE next action to achieve the goal.
Specify coordinates (x, y) strictly as numbers on a grid from 0 to 1000.
If you need to draw or drag — use "drag" with x1, y1, x2, y2.
Do not send "done" until the goal is fully achieved and the result is visible on the screenshot.
Respond ONLY with valid JSON without explanations or markdown:
{"action": "move", "x": 500, "y": 300}
{"action": "click", "x": 500, "y": 300}
{"action": "double_click", "x": 500, "y": 300}
{"action": "right_click", "x": 500, "y": 300}
{"action": "drag", "x1": 400, "y1": 400, "x2": 600, "y2": 600}
{"action": "type", "text": "text"}
{"action": "hotkey", "keys": ["ctrl", "c"]}
{"action": "press", "key": "enter"}
{"action": "wait"}
{"action": "done"}"""


def is_esc_pressed() -> bool:
    return bool(ctypes.windll.user32.GetAsyncKeyState(0x1B) & 0x8000)


def get_screenshot_data_uri(sct: mss.MSS) -> str:
    raw = sct.grab(sct.monitors[PRIMARY_MONITOR])
    img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")

    ratio = MAX_IMG_WIDTH / img.width
    new_size = (MAX_IMG_WIDTH, int(img.height * ratio))
    img = img.resize(new_size, Image.Resampling.BILINEAR)

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=65, optimize=True)
    b64 = base64.b64encode(buf.getvalue()).decode("utf-8")
    return f"data:image/jpeg;base64,{b64}"


def extract_json(text: str) -> dict:
    matches = re.findall(r"\{[^{}]*\}", text, re.DOTALL)
    if not matches:
        raise ValueError(f"JSON not found in response: {text}")
    return json.loads(matches[-1])


def to_screen_xy(norm_x, norm_y) -> tuple[int, int]:
    x = int(float(norm_x) / 1000 * SCREEN_W)
    y = int(float(norm_y) / 1000 * SCREEN_H)
    # 5px padding from screen edges to prevent FailSafe corner trigger
    x = max(5, min(SCREEN_W - 6, x))
    y = max(5, min(SCREEN_H - 6, y))
    return x, y


def parse_coords(cmd: dict) -> tuple[int, int]:
    raw_x = cmd.get("x")
    raw_y = cmd.get("y")

    if isinstance(raw_x, (list, tuple)) and len(raw_x) >= 2:
        norm_x, norm_y = raw_x[:2]
    elif "point" in cmd and isinstance(cmd["point"], (list, tuple)) and len(cmd["point"]) >= 2:
        norm_x, norm_y = cmd["point"][:2]
    else:
        norm_x, norm_y = raw_x, raw_y

    return to_screen_xy(norm_x, norm_y)


def execute_action(cmd: dict):
    act = cmd.get("action")

    if act in ("move", "click", "double_click", "right_click"):
        x, y = parse_coords(cmd)
        pyautogui.moveTo(x, y, duration=0.05)
        if act == "click":
            pyautogui.click()
        elif act == "double_click":
            pyautogui.doubleClick()
        elif act == "right_click":
            pyautogui.rightClick()

    elif act == "drag":
        x1_raw = cmd.get("x1", cmd.get("start_x", cmd.get("x")))
        y1_raw = cmd.get("y1", cmd.get("start_y", cmd.get("y")))
        x2_raw = cmd.get("x2", cmd.get("end_x"))
        y2_raw = cmd.get("y2", cmd.get("end_y"))

        if x2_raw is None or y2_raw is None:
            raise ValueError(f"End coordinates x2/y2 were not provided for drag: {cmd}")

        x1, y1 = to_screen_xy(x1_raw, y1_raw)
        x2, y2 = to_screen_xy(x2_raw, y2_raw)
        pyautogui.moveTo(x1, y1, duration=0.05)
        pyautogui.dragTo(x2, y2, duration=0.2, button="left")

    elif act == "type":
        pyperclip.copy(str(cmd["text"]))
        pyautogui.hotkey("ctrl", "v")

    elif act == "hotkey":
        keys = cmd["keys"]
        if isinstance(keys, str):
            keys = [k.strip() for k in keys.split("+")]
        pyautogui.hotkey(*keys)

    elif act == "press":
        key = str(cmd["key"]).lower()
        if key not in ("esc", "escape"):  # prevent the model from pressing ESC and stopping itself
            pyautogui.press(key)

    elif act == "wait":
        time.sleep(1.5)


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
    raise ValueError(f"Empty response from model. Raw API response: {resp}")


def run_agent(goal: str, max_steps: int = 100):
    if not CLOUDFLARE_ACCOUNT_ID or not CLOUDFLARE_API_TOKEN:
        print("Error: set CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN.")
        return

    history = []
    print(f"Goal: {goal} | Screen: {SCREEN_W}x{SCREEN_H} | Model: {MODEL} | Step limit: {max_steps}")
    print("To stop the task, hold ESC or move the mouse to a corner of the screen.\n")
    time.sleep(0.5)

    session = requests.Session()
    session.headers.update({
        "Authorization": f"Bearer {CLOUDFLARE_API_TOKEN}",
        "Content-Type": "application/json",
    })

    try:
        with mss.MSS() as sct:
            for step in range(1, max_steps + 1):
                if is_esc_pressed():
                    print("\n[Task stopped by user via ESC]")
                    break

                t0 = time.perf_counter()
                image_uri = get_screenshot_data_uri(sct)

                body = {
                    "messages": [
                        {"role": "system", "content": SYSTEM_PROMPT},
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "text",
                                    "text": f"Goal: {goal}\nStep: {step}/{max_steps}\nRecent actions: {history[-6:]}"
                                },
                                {
                                    "type": "image_url",
                                    "image_url": {"url": image_uri}
                                }
                            ]
                        }
                    ],
                    "temperature": 0.1,
                    "max_tokens": 1500,
                    "chat_template_kwargs": {
                        "thinking": False,
                        "enable_thinking": False
                    },
                }

                try:
                    r = session.post(API_URL, json=body, timeout=45)
                except requests.RequestException as req_err:
                    print(f"[Step {step} | Network error: {req_err}, retrying...]")
                    time.sleep(1.0)
                    continue

                dt = time.perf_counter() - t0

                if not r.text.strip():
                    print(f"[Step {step} | Empty response HTTP {r.status_code}, retrying...]")
                    time.sleep(1.0)
                    continue

                try:
                    resp = r.json()
                except ValueError:
                    print(f"[Step {step} | Non-JSON response (HTTP {r.status_code}): {r.text[:200]}]")
                    break

                if resp.get("errors"):
                    print("Cloudflare API error:", resp["errors"])
                    break

                if is_esc_pressed():
                    print("\n[Task stopped by user via ESC]")
                    break

                try:
                    reply = extract_reply_text(resp)
                    print(f"[Step {step}/{max_steps} | {dt:.2f}s] Response: {reply}")
                    cmd = extract_json(reply)
                except Exception as parse_err:
                    print(f"[Step {step} | Response parse error: {parse_err}, trying next step...]")
                    history.append(f"ERROR: {parse_err}")
                    continue

                if cmd.get("action") == "done":
                    print("Model reported: task completed (done).")
                    break

                try:
                    execute_action(cmd)
                    history.append(reply)
                except Exception as act_err:
                    print(f"[Step {step} | Command execution error {cmd}: {act_err}]")
                    history.append(f"FAILED_ACTION {cmd}: {act_err}")

                for _ in range(5):
                    if is_esc_pressed():
                        print("\n[Task stopped by user via ESC]")
                        return
                    time.sleep(0.05)
            else:
                print(f"\n[Reached limit of {max_steps} steps]")

    except pyautogui.FailSafeException:
        print("\n[Emergency task stop: cursor moved to screen corner]")
    finally:
        session.close()


if __name__ == "__main__":
    while True:
        try:
            print("-" * 50)
            task = input("What to do on the PC (or 'exit' to quit): ").strip()
            if not task:
                continue
            if task.lower() in ("exit", "quit"):
                print("Exiting program.")
                break
            run_agent(task, max_steps=100)
        except (KeyboardInterrupt, EOFError):
            print("\nExiting program.")
            break