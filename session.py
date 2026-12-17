import base64
import ctypes
import io
import json
import os
import queue
import re
import subprocess
import threading
import time
import mss
import pyautogui
import pyperclip
import requests
from PIL import Image

# === CLOUDFLARE AND MODEL SETTINGS ===
#CLOUDFLARE_ACCOUNT_ID = os.getenv("CLOUDFLARE_ACCOUNT_ID", "e017d3ffce03c77a1da568f9ba74f6b4")
CLOUDFLARE_ACCOUNT_ID = os.getenv("CLOUDFLARE_ACCOUNT_ID", "078b9c69c201aa567d837283fdcf0b65")
#CLOUDFLARE_API_TOKEN = os.getenv("CLOUDFLARE_API_TOKEN", "cfut_oO47sh9kjZrEltoznIyAprrfTrd54N1GM63bBPka7d62d4c7")
CLOUDFLARE_API_TOKEN = os.getenv("CLOUDFLARE_API_TOKEN", "cfut_KPEENw12IldRmW3l2SPLW9SaUVwdnGOoblhmuKb4ec424d54")

MODEL = "@cf/google/gemma-4-26b-a4b-it"
API_URL = f"https://api.cloudflare.com/client/v4/accounts/{CLOUDFLARE_ACCOUNT_ID}/ai/run/{MODEL}"

# === VOICE SERVER, GAME SERVICE, SCREEN, AND TTS SETTINGS ===
VOICE_SERVER_URL = "http://127.0.0.1:8095"
GAME_SERVER_URL = "http://127.0.0.1:8096"
GAME_WINDOW_TITLE = "Pragmata"  # Game window title substring (if empty — full screen)

USE_TTS = True
MAX_IMG_WIDTH = 2048
PRIMARY_MONITOR = 1

pyautogui.FAILSAFE = True
pyautogui.PAUSE = 0.02
SCREEN_W, SCREEN_H = pyautogui.size()

# === PROMPTS ===
SESSION_SYSTEM_PROMPT = (
    "You are a voice assistant in an active dialogue and a PC operator on Windows. "
    "Never greet the user or ask 'how can I help you'. "
    "Respond directly to the point, strictly in 1-2 short conversational sentences "
    "without lists, asterisks, or markdown formatting. "
    "If the user asks to play or perform an action inside a game, "
    "respond strictly in the format:\n"
    "PLAY_GAME: <short and exact in-game goal>\n"
    "If the user asks to perform an action on the computer (open a program, click, "
    "type, find on screen, chat/talk with an AI or bot, etc.), respond strictly in the format:\n"
    "RUN_TASK: <short and exact goal for the GUI agent>\n"
    "For example: RUN_TASK: Open Notepad and type Hello"
)

AGENT_SYSTEM_PROMPT = """You are a smart autonomous GUI agent on Windows. Assess the situation from the screenshot and choose ONE next action.
Specify coordinates (x, y) strictly as numbers on a grid from 0 to 1000.

CRITICAL BEHAVIOR RULES:
1. ERROR AND UNWANTED WINDOW CONTROL: Before every action, check the screenshot. If the previous click missed and opened an unwanted window, menu, tab, or ad — FIRST close it (click the X in the corner, press "esc", or hotkey ["alt", "f4"]), and only then return to the main goal.
2. AUTONOMOUS DIALOGUE WITH AN AI / BOT: If the goal is to chat, debate, or carry on a dialogue with an AI/bot in a chat:
   - DO NOT send "done" after the first message!
   - Loop algorithm: click the input field -> type (a meaningful reply based on the conversation context) -> press "enter" -> action "wait" (while the other side finishes typing a reply).
   - When a new reply appears on the screenshot, read it, formulate a logical continuation of the conversation, and send the next message.
   - End the dialogue ("done") only if the other side said goodbye, the requested number of messages has been reached, or the specific conversation goal is achieved.
3. Aim strictly at the center of buttons and input fields. If the text is long — use "type".

Respond ONLY with valid JSON containing a short "thought" field (what you see and the plan) and the action parameters:
{"thought": "I see an unwanted settings window, closing it with the X button", "action": "click", "x": 950, "y": 50}
{"thought": "moving the cursor", "action": "move", "x": 500, "y": 300}
{"thought": "double-clicking the shortcut", "action": "double_click", "x": 500, "y": 300}
{"thought": "right-clicking", "action": "right_click", "x": 500, "y": 300}
{"thought": "dragging the element", "action": "drag", "x1": 400, "y1": 400, "x2": 600, "y2": 600}
{"thought": "typing a reply", "action": "type", "text": "text"}
{"thought": "pressing a hotkey combination", "action": "hotkey", "keys": ["ctrl", "w"]}
{"thought": "sending the message", "action": "press", "key": "enter"}
{"thought": "waiting for the AI to finish typing", "action": "wait"}
{"thought": "the goal is fully achieved", "action": "done"}"""

VISION_SYSTEM_PROMPT = (
    "You are a visual screen inspection module for Windows. "
    "From the screenshot, briefly and concisely describe what is currently open, what text/result "
    "or errors are visible on the screen, and whether the user's requested task has been completed. "
    "No lists or fluff, 1-3 short sentences."
)

SCREEN_QUERY_KEYWORDS = (
    "screen", "screenshot", "look", "check", "see", "visible",
    "result", "content", "what's there", "what is on", "what's open", "opened",
    "written", "text", "error", "worked", "did", "done", "window"
)


def needs_screen_check(user_text: str) -> bool:
    low = user_text.lower()
    return any(kw in low for kw in SCREEN_QUERY_KEYWORDS)


# === SCREEN AND PARSING UTILITIES ===
def grab_screenshot_uri(sct: mss.MSS) -> str:
    raw = sct.grab(sct.monitors[PRIMARY_MONITOR])
    img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")

    ratio = MAX_IMG_WIDTH / img.width
    new_size = (MAX_IMG_WIDTH, int(img.height * ratio))
    img = img.resize(new_size, Image.Resampling.BILINEAR)

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=65, optimize=True)
    b64 = base64.b64encode(buf.getvalue()).decode("utf-8")
    return f"data:image/jpeg;base64,{b64}"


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


def extract_json(text: str) -> dict:
    matches = re.findall(r"\{[^{}]*\}", text, re.DOTALL)
    if not matches:
        raise ValueError(f"JSON not found in response: {text}")
    return json.loads(matches[-1])


def to_screen_xy(norm_x, norm_y) -> tuple[int, int]:
    x = int(float(norm_x) / 1000 * SCREEN_W)
    y = int(float(norm_y) / 1000 * SCREEN_H)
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
        if key not in ("esc", "escape"):
            pyautogui.press(key)

    elif act == "wait":
        time.sleep(1.5)


def is_esc_pressed() -> bool:
    return bool(ctypes.windll.user32.GetAsyncKeyState(0x1B) & 0x8000)


# === GAME SERVICE CLIENT (127.0.0.1:8096) ===
def start_game_task(game_session: requests.Session, goal: str, max_steps: int = 80) -> tuple[bool, str]:
    try:
        r = game_session.post(
            f"{GAME_SERVER_URL}/play",
            json={"goal": goal, "window_title": GAME_WINDOW_TITLE, "max_steps": max_steps},
            timeout=5,
        )
        data = r.json()
        return bool(data.get("ok", r.status_code == 200)), str(data.get("message", ""))
    except requests.RequestException as e:
        return False, f"game service unavailable ({e})"


def stop_game_task(game_session: requests.Session) -> str:
    try:
        r = game_session.post(f"{GAME_SERVER_URL}/stop", timeout=5)
        data = r.json()
        return str(data.get("message", "stopped"))
    except requests.RequestException as e:
        return f"could not reach game service ({e})"


def get_game_status(game_session: requests.Session) -> str:
    try:
        r = game_session.get(f"{GAME_SERVER_URL}/status", timeout=2)
        if r.status_code == 200:
            st = r.json()
            if st.get("running"):
                return f"in-game task running '{st.get('goal')}', step {st.get('step')}/{st.get('max_steps')}"
            if st.get("last_result"):
                return f"game agent is idle, last status: {st.get('last_result')}"
    except Exception:
        pass
    return "game agent is idle"


# === THIRD THREAD: ON-DEMAND SCREEN WATCHER ===
class ScreenWatcher:
    def __init__(self, api_url: str, api_token: str):
        self.api_url = api_url
        self.api_token = api_token
        self._jobs: queue.Queue[tuple[str, queue.Queue[str]]] = queue.Queue()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def ask_screen(self, question: str, timeout: float = 35.0) -> str:
        reply_q: queue.Queue[str] = queue.Queue(maxsize=1)
        self._jobs.put((question, reply_q))
        try:
            return reply_q.get(timeout=timeout)
        except queue.Empty:
            return "could not get a quick description of the screen"

    def close(self):
        self._stop.set()
        self._jobs.put(("", queue.Queue()))

    def _loop(self):
        vision_session = requests.Session()
        vision_session.headers.update({
            "Authorization": f"Bearer {self.api_token}",
            "Content-Type": "application/json",
        })

        try:
            with mss.MSS() as sct:
                while not self._stop.is_set():
                    question, reply_q = self._jobs.get()
                    if self._stop.is_set():
                        break
                    try:
                        image_uri = grab_screenshot_uri(sct)
                        body = {
                            "messages": [
                                {"role": "system", "content": VISION_SYSTEM_PROMPT},
                                {
                                    "role": "user",
                                    "content": [
                                        {"type": "text", "text": f"User question: {question}"},
                                        {"type": "image_url", "image_url": {"url": image_uri}},
                                    ],
                                },
                            ],
                            "temperature": 0.2,
                            "max_tokens": 180,
                            "chat_template_kwargs": {
                                "thinking": False,
                                "enable_thinking": False,
                            },
                        }
                        r = vision_session.post(self.api_url, json=body, timeout=30)
                        r.raise_for_status()
                        resp = r.json()
                        raw_text = extract_reply_text(resp)
                        clean = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.DOTALL).strip()
                        result_text = clean or "could not make out anything on the screen"
                    except Exception as e:
                        result_text = f"screen inspection error: {e}"

                    try:
                        reply_q.put_nowait(result_text)
                    except queue.Full:
                        pass
        finally:
            vision_session.close()


# === SECOND THREAD: BACKGROUND GUI AGENT ===
class BackgroundTaskManager:
    def __init__(self, api_url: str, api_token: str):
        self.api_url = api_url
        self.api_token = api_token
        self.lock = threading.Lock()
        self.thread: threading.Thread | None = None
        self.stop_event = threading.Event()
        self.running = False
        self.goal = ""
        self.step = 0
        self.max_steps = 100
        self.status_text = "idle"
        self.last_result = ""

    def start(self, goal: str, max_steps: int = 100) -> tuple[bool, str]:
        with self.lock:
            if self.running:
                return False, f"a task is already running: {self.goal}"
            self.stop_event.clear()
            self.running = True
            self.goal = goal
            self.step = 0
            self.max_steps = max_steps
            self.status_text = f"running ({goal})"
            self.thread = threading.Thread(
                target=self._worker,
                args=(goal, max_steps),
                daemon=True,
            )
            self.thread.start()
            return True, "started"

    def stop(self) -> str:
        with self.lock:
            if not self.running:
                return "there is no active background task right now"
            self.stop_event.set()
            self.status_text = f"stopping task: {self.goal}"
            return f"sent stop signal for task: {self.goal}"

    def snapshot(self) -> str:
        with self.lock:
            if self.running:
                return f"background task running '{self.goal}', step {self.step}/{self.max_steps}"
            if self.last_result:
                return f"no background tasks running, last status: {self.last_result}"
            return "no background tasks right now"

    def _set_step(self, step: int):
        with self.lock:
            self.step = step
            self.status_text = f"running ({self.goal}), step {step}/{self.max_steps}"

    def _finish(self, result_msg: str):
        with self.lock:
            self.running = False
            self.last_result = result_msg
            self.status_text = result_msg

    def _should_stop(self) -> bool:
        return self.stop_event.is_set() or is_esc_pressed()

    def _worker(self, goal: str, max_steps: int):
        history = []
        agent_session = requests.Session()
        agent_session.headers.update({
            "Authorization": f"Bearer {self.api_token}",
            "Content-Type": "application/json",
        })

        print(f"\n[BG/Agent] Starting task: {goal} | Screen: {SCREEN_W}x{SCREEN_H}")
        print("[BG/Agent] To stop: say 'stop' or hold ESC / move the mouse to a corner.\n")
        time.sleep(0.5)

        try:
            with mss.MSS() as sct:
                for step in range(1, max_steps + 1):
                    if self._should_stop():
                        print("\n[BG/Agent] Task stopped.")
                        self._finish(f"stopped at step {step}: {goal}")
                        return

                    self._set_step(step)
                    t0 = time.perf_counter()
                    image_uri = grab_screenshot_uri(sct)

                    body = {
                        "messages": [
                            {"role": "system", "content": AGENT_SYSTEM_PROMPT},
                            {
                                "role": "user",
                                "content": [
                                    {
                                        "type": "text",
                                        "text": f"Goal: {goal}\nStep: {step}/{max_steps}\nRecent actions: {history[-6:]}",
                                    },
                                    {
                                        "type": "image_url",
                                        "image_url": {"url": image_uri},
                                    },
                                ],
                            },
                        ],
                        "temperature": 0.1,
                        "max_tokens": 1500,
                        "chat_template_kwargs": {
                            "thinking": False,
                            "enable_thinking": False,
                        },
                    }

                    try:
                        r = agent_session.post(self.api_url, json=body, timeout=45)
                    except requests.RequestException as req_err:
                        print(f"[BG Step {step} | Network error: {req_err}, retrying...]")
                        time.sleep(1.0)
                        continue

                    dt = time.perf_counter() - t0

                    if not r.text.strip():
                        print(f"[BG Step {step} | Empty response HTTP {r.status_code}, retrying...]")
                        time.sleep(1.0)
                        continue

                    try:
                        resp = r.json()
                    except ValueError:
                        print(f"[BG Step {step} | Non-JSON response (HTTP {r.status_code}): {r.text[:200]}]")
                        self._finish(f"API response error at step {step}: {goal}")
                        return

                    if resp.get("errors"):
                        print("[BG] Cloudflare API error:", resp["errors"])
                        self._finish(f"API error at step {step}: {goal}")
                        return

                    if self._should_stop():
                        print("\n[BG/Agent] Task stopped.")
                        self._finish(f"stopped at step {step}: {goal}")
                        return

                    try:
                        reply = extract_reply_text(resp)
                        print(f"[BG Step {step}/{max_steps} | {dt:.2f}s] Action: {reply}")
                        cmd = extract_json(reply)
                    except Exception as parse_err:
                        print(f"[BG Step {step} | Parse error: {parse_err}, trying next step...]")
                        history.append(f"ERROR: {parse_err}")
                        continue

                    if cmd.get("action") == "done":
                        print(f"\n[BG/Agent] Task completed: {goal}")
                        self._finish(f"completed: {goal}")
                        return

                    try:
                        execute_action(cmd)
                        history.append(reply)
                    except Exception as act_err:
                        print(f"[BG Step {step} | Execution error {cmd}: {act_err}]")
                        history.append(f"FAILED_ACTION {cmd}: {act_err}")

                    for _ in range(5):
                        if self._should_stop():
                            print("\n[BG/Agent] Task stopped.")
                            self._finish(f"stopped at step {step}: {goal}")
                            return
                        time.sleep(0.05)

                print(f"\n[BG/Agent] Reached limit of {max_steps} steps")
                self._finish(f"step limit reached: {goal}")
        except pyautogui.FailSafeException:
            print("\n[BG/Agent] Emergency stop: cursor moved to screen corner")
            self._finish(f"stopped by FailSafe: {goal}")
        finally:
            agent_session.close()


# === VOICE AND API UTILITIES ===
def speak(text: str):
    if not USE_TTS or not text:
        return
    clean_text = text.replace('"', " ").replace("'", " ").replace("\n", " ")
    ps_cmd = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        "$s.Rate = 1; "
        f'$s.Speak("{clean_text}");'
    )
    subprocess.Popen(
        ["powershell", "-NoProfile", "-Command", ps_cmd],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def poll_voice_server(voice_session: requests.Session) -> str:
    while True:
        try:
            r = voice_session.get(f"{VOICE_SERVER_URL}/listen", timeout=120)
            r.raise_for_status()
            data = r.json()
            if data.get("error"):
                print(f"\n[voice_server error]: {data['error']}")
                time.sleep(1.0)
                continue
            return str(data.get("text", "")).strip()
        except requests.RequestException as e:
            print(f"\n[No connection to {VOICE_SERVER_URL}]: {e}. Retrying in 1 sec...")
            time.sleep(1.0)


# === FIRST THREAD: DIALOGUE SESSION ===
def reset_history():
    return [
        {"role": "system", "content": SESSION_SYSTEM_PROMPT},
        {"role": "user", "content": "connection check"},
        {"role": "assistant", "content": "Online. Go ahead."},
    ]


def main():
    if not CLOUDFLARE_ACCOUNT_ID or not CLOUDFLARE_API_TOKEN:
        print("Error: set CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN.")
        return

    history = reset_history()
    session = requests.Session()
    session.headers.update({
        "Authorization": f"Bearer {CLOUDFLARE_API_TOKEN}",
        "Content-Type": "application/json",
    })

    voice_session = requests.Session()
    voice_session.proxies = {"http": None, "https": None}

    game_session = requests.Session()
    game_session.proxies = {"http": None, "https": None}

    bg_tasks = BackgroundTaskManager(API_URL, CLOUDFLARE_API_TOKEN)
    screen_watcher = ScreenWatcher(API_URL, CLOUDFLARE_API_TOKEN)

    print(
        f"Session started (model: {MODEL}, voice: {VOICE_SERVER_URL}, game: {GAME_SERVER_URL})."
    )
    print("Commands: 'reset', 'status', 'stop', 'stop game', 'exit'.\n")

    try:
        while True:
            try:
                user_text = poll_voice_server(voice_session)
            except (KeyboardInterrupt, EOFError):
                break

            if not user_text or len(user_text) < 2:
                continue

            print(f"You: {user_text}")
            normalized = user_text.lower().strip(".!?")

            if normalized in ("exit", "quit"):
                bg_tasks.stop()
                stop_game_task(game_session)
                break
            if normalized in ("reset",):
                history = reset_history()
                print("[Context cleared]\n")
                speak("Context cleared.")
                continue
            if normalized in ("stop game", "stop playing"):
                stop_msg = stop_game_task(game_session)
                print(f"Agent: {stop_msg}")
                speak(stop_msg)
                continue
            if normalized in ("status", "task status", "how is the task"):
                status_msg = f"{bg_tasks.snapshot()}. {get_game_status(game_session)}"
                print(f"Agent: {status_msg}")
                speak(status_msg)
                continue
            if normalized in ("stop", "cancel", "stop task"):
                stop_msg = bg_tasks.stop()
                print(f"Agent: {stop_msg}")
                speak(stop_msg)
                continue

            screen_summary = ""
            if needs_screen_check(user_text):
                print("[Screen thread] Checking what is currently on screen...")
                screen_summary = screen_watcher.ask_screen(user_text)
                print(f"[Screen thread]: {screen_summary}")

            prompt_parts = [
                f"[Background state: {bg_tasks.snapshot()}]",
                f"[Game state: {get_game_status(game_session)}]",
            ]
            if screen_summary:
                prompt_parts.append(f"[Current screen data: {screen_summary}]")
            prompt_parts.append(user_text)

            history.append({"role": "user", "content": "\n".join(prompt_parts)})
            if len(history) > 7:
                del history[1:-6]

            payload = {
                "messages": history,
                "max_tokens": 120,
                "temperature": 0.5,
                "chat_template_kwargs": {
                    "thinking": False,
                    "enable_thinking": False,
                },
            }

            try:
                r = session.post(API_URL, json=payload, timeout=30)
                r.raise_for_status()
                resp = r.json()
                if resp.get("errors"):
                    print("Cloudflare API error:", resp["errors"])
                    history.pop()
                    continue
                reply = extract_reply_text(resp)
            except Exception as e:
                print(f"\n[Server connection error]: {e}")
                history.pop()
                continue

            clean_reply = re.sub(r"<think>.*?</think>", "", reply, flags=re.DOTALL).strip()
            if not clean_reply:
                history.pop()
                continue

            history.append({"role": "assistant", "content": clean_reply})
            if clean_reply.startswith("PLAY_GAME:"):
                goal = clean_reply.split("PLAY_GAME:", 1)[1].strip()
                ok, info = start_game_task(game_session, goal, max_steps=80)
                msg_out = f"Started in game: {goal}" if ok else f"Failed to start game task: {info}"
                print(f"Agent: {msg_out}")
                speak("Started in game." if ok else info)
            elif clean_reply.startswith("RUN_TASK:"):
                task_goal = clean_reply.split("RUN_TASK:", 1)[1].strip()
                started, info = bg_tasks.start(task_goal, max_steps=100)
                if started:
                    msg_out = f"Started in background: {task_goal}"
                    print(f"Agent: {msg_out}")
                    speak("Started in background.")
                else:
                    msg_out = f"Cannot start, {info}."
                    print(f"Agent: {msg_out}")
                    speak(msg_out)
            else:
                print(f"Agent: {clean_reply}")
                speak(clean_reply)
    finally:
        screen_watcher.close()
        bg_tasks.stop()
        stop_game_task(game_session)
        session.close()
        voice_session.close()
        game_session.close()


if __name__ == "__main__":
    main()