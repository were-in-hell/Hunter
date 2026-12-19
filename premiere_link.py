"""Hunter <-> Premiere Pro link.

* install(): puts the Hunter Bridge extension into Premiere and allows unsigned
  extensions to load (Adobe's documented "PlayerDebugMode" switch).
* status() / send(): talk to the bridge through a folder in %APPDATA%\\Slice\\bridge
  (Mac: ~/Library/Application Support/Slice/bridge).
* PasteHook: when you copy a clip in Hunter and press Ctrl+V (or Ctrl+Shift+V; Cmd on a Mac)
  while Premiere is in front, Hunter catches the keystroke and asks the bridge to
  import the clip into the selected bin (or onto the timeline at the playhead).
  Any other Ctrl+V — when Hunter's clip isn't what's on the clipboard, or another
  app is in front — passes straight through untouched.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import threading
import time
import uuid
from pathlib import Path

IS_WINDOWS = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"
HERE = Path(__file__).resolve().parent
EXT_SRC = HERE / "premiere_bridge"
EXT_ID = "com.slice.bridge"


def _appdata() -> Path:
    if IS_MAC:
        return Path.home() / "Library" / "Application Support"
    return Path(os.environ.get("APPDATA") or (Path.home() / ".config"))


BRIDGE_DIR = _appdata() / "Slice" / "bridge"
INBOX, OUTBOX = BRIDGE_DIR / "in", BRIDGE_DIR / "out"


# ----------------------------------------------------------------- install

def ext_dest() -> Path:
    return _appdata() / "Adobe" / "CEP" / "extensions" / EXT_ID


def is_installed() -> bool:
    return (ext_dest() / "CSXS" / "manifest.xml").exists()


def install() -> str:
    """Copy the extension into Premiere's extensions folder and enable unsigned extensions."""
    dest = ext_dest()
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    shutil.copytree(EXT_SRC, dest)
    if IS_WINDOWS:
        import winreg
        for v in range(9, 21):                       # CEP 9 … 20: Premiere 2019 → 2027 and later
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"Software\Adobe\CSXS.{v}") as k:
                winreg.SetValueEx(k, "PlayerDebugMode", 0, winreg.REG_SZ, "1")
    elif IS_MAC:
        import subprocess
        for v in range(9, 21):
            subprocess.run(["defaults", "write", f"com.adobe.CSXS.{v}", "PlayerDebugMode", "1"],
                           capture_output=True, timeout=10)
        try:            # make sure Premiere reads the fresh value rather than a cached one
            subprocess.run(["killall", "-u", os.environ.get("USER", ""), "cfprefsd"], capture_output=True, timeout=10)
        except Exception:  # noqa: BLE001
            pass
    return str(dest)


# ----------------------------------------------------------------- messaging

_last_good: dict | None = None


def status(max_age: float = 6.0) -> dict | None:
    """The bridge's last heartbeat, or None if Premiere/the bridge isn't running."""
    global _last_good
    f = BRIDGE_DIR / "status.json"
    data = None
    for _ in range(3):                       # the bridge may be mid-write; try again briefly
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            break
        except FileNotFoundError:
            break                            # no bridge running: nothing to wait for (this runs every 2.5 s)
        except (OSError, ValueError):
            time.sleep(0.02)
    if data is None:
        data = _last_good
    if not data:
        return None
    if time.time() * 1000 - float(data.get("time", 0)) > max_age * 1000:
        return None
    _last_good = data
    return data


def send(action: str, paths: list[str] | None = None, timeout: float = 20.0) -> dict:
    """Ask the bridge to do something; waits for its answer."""
    INBOX.mkdir(parents=True, exist_ok=True)
    OUTBOX.mkdir(parents=True, exist_ok=True)
    cid = uuid.uuid4().hex
    tmp = INBOX / f"{cid}.tmp"
    tmp.write_text(json.dumps({"action": action, "paths": paths or []}), encoding="utf-8")
    tmp.replace(INBOX / f"{cid}.json")            # appear atomically
    reply = OUTBOX / f"{cid}.json"
    end = time.time() + timeout
    while time.time() < end:
        if reply.exists():
            time.sleep(0.03)
            try:
                data = json.loads(reply.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            reply.unlink(missing_ok=True)
            return data
        time.sleep(0.05)
    # Nobody picked it up: clean up so it doesn't fire later by surprise.
    (INBOX / f"{cid}.json").unlink(missing_ok=True)
    raise TimeoutError("Premiere didn't answer. Is Premiere open with the Hunter Bridge installed? "
                       "(Restart Premiere once after installing.)")


# ----------------------------------------------------------------- paste hook

def mac_accessibility_ok(prompt: bool = False) -> bool | None:
    """Mac: may Hunter watch keystrokes? (System Settings > Privacy & Security > Accessibility.)"""
    if not IS_MAC:
        return None
    try:
        from ApplicationServices import AXIsProcessTrustedWithOptions, kAXTrustedCheckOptionPrompt
        return bool(AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: bool(prompt)}))
    except Exception:  # noqa: BLE001
        try:
            import ctypes
            import ctypes.util
            lib = ctypes.cdll.LoadLibrary(ctypes.util.find_library("ApplicationServices"))
            return bool(lib.AXIsProcessTrusted())
        except Exception:  # noqa: BLE001
            return None


class PasteHook:
    """Keyboard hook that turns Ctrl+V (Windows) / Cmd+V (Mac) in Premiere into a Hunter paste."""

    def __init__(self, on_paste):
        self.on_paste = on_paste           # called (from the hook thread) with ("primary"|"alternate", app)
        self.catch_resolve = False         # Resolve Studio reachable? Then Hunter handles the paste there too
        self.armed_seq = None              # clipboard sequence number when Hunter put its clip there
        self._thread = None
        self._tid = None
        self._pid_cache: dict[int, bool] = {}
        self._loop = None
        self.error = ""                    # Mac: why the hook couldn't start (e.g. no Accessibility permission)
        self.active = False

    def arm(self):
        if IS_WINDOWS:
            import ctypes
            self.armed_seq = ctypes.windll.user32.GetClipboardSequenceNumber()
        elif IS_MAC:
            try:
                from AppKit import NSPasteboard
                self.armed_seq = int(NSPasteboard.generalPasteboard().changeCount())
            except Exception:  # noqa: BLE001
                self.armed_seq = None

    def start(self):
        if self._thread or not (IS_WINDOWS or IS_MAC):
            return
        target = self._run if IS_WINDOWS else self._run_mac
        self._thread = threading.Thread(target=target, name="slice-paste-hook", daemon=True)
        self._thread.start()

    def restart(self):
        """Mac: try again after the user grants Accessibility permission."""
        if IS_MAC and not self.active:
            self._thread = None
            self.start()

    def stop(self):
        if IS_WINDOWS and self._tid:
            import ctypes
            ctypes.windll.user32.PostThreadMessageW(self._tid, 0x0012, 0, 0)   # WM_QUIT
        elif IS_MAC and self._loop is not None:
            try:
                import Quartz
                Quartz.CFRunLoopStop(self._loop)
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------- macOS

    def _app_of_pid(self, pid: int) -> str:
        if pid in self._pid_cache:
            return self._pid_cache[pid]
        result = ""
        try:
            from AppKit import NSRunningApplication
            app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
            if app is not None:
                bid = str(app.bundleIdentifier() or "").lower()
                name = str(app.localizedName() or "").lower()
                if bid.startswith("com.adobe.premierepro") or "premiere" in name:
                    result = "premiere"
                elif "davinciresolve" in bid or "resolve" in name:
                    result = "resolve"
        except Exception:  # noqa: BLE001
            pass
        if len(self._pid_cache) > 64:
            self._pid_cache.clear()
        self._pid_cache[pid] = result
        return result

    def _front_app(self) -> str:
        try:
            from AppKit import NSWorkspace
            app = NSWorkspace.sharedWorkspace().frontmostApplication()
            return self._app_of_pid(int(app.processIdentifier())) if app is not None else ""
        except Exception:  # noqa: BLE001
            return ""

    def _decide(self, app: str, alt: bool) -> bool:
        """Hand the paste to Hunter? Returns True to swallow the keystroke."""
        kind = "alternate" if alt else "primary"
        if app == "premiere" or (app == "resolve" and self.catch_resolve):
            threading.Thread(target=self.on_paste, args=(kind, app), daemon=True).start()
            return True
        if app == "resolve":                     # free Resolve: let it through, Hunter just shows a tip
            threading.Thread(target=self.on_paste, args=(kind, "resolve-free"), daemon=True).start()
        return False

    def _run_mac(self):
        try:
            import Quartz
            from AppKit import NSPasteboard
        except Exception as e:  # noqa: BLE001
            self.error = f"pyobjc missing ({e}) - rerun setup"
            return
        KEY_V, KEY_C, KEY_X = 9, 8, 7                   # kVK_ANSI_V / C / X
        CMD, SHIFT = Quartz.kCGEventFlagMaskCommand, Quartz.kCGEventFlagMaskShift
        BLOCK = Quartz.kCGEventFlagMaskControl | Quartz.kCGEventFlagMaskAlternate
        tap_ref = [None]

        def callback(proxy, etype, event, refcon):
            if etype in (Quartz.kCGEventTapDisabledByTimeout, Quartz.kCGEventTapDisabledByUserInput):
                if tap_ref[0] is not None:               # macOS switched us off for being slow: switch back on
                    Quartz.CGEventTapEnable(tap_ref[0], True)
                return event
            try:
                if etype == Quartz.kCGEventKeyDown and self.armed_seq is not None:
                    code = Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventKeycode)
                    flags = Quartz.CGEventGetFlags(event)
                    if code in (KEY_C, KEY_X) and flags & CMD:
                        self.armed_seq = None            # copying something else: Hunter's clip is old news
                    elif (code == KEY_V and flags & CMD and not flags & BLOCK
                            and int(NSPasteboard.generalPasteboard().changeCount()) == self.armed_seq):
                        pid = Quartz.CGEventGetIntegerValueField(event, Quartz.kCGEventTargetUnixProcessID)
                        app = (self._app_of_pid(int(pid)) if pid else "") or self._front_app()
                        if self._decide(app, bool(flags & SHIFT)):
                            return None                  # swallow: the editor never sees this Cmd+V
            except Exception:  # noqa: BLE001 - never let the tap die
                pass
            return event

        self._callback = callback                       # keep a reference
        mask = Quartz.CGEventMaskBit(Quartz.kCGEventKeyDown)
        tap = Quartz.CGEventTapCreate(Quartz.kCGSessionEventTap, Quartz.kCGHeadInsertEventTap,
                                      Quartz.kCGEventTapOptionDefault, mask, callback, None)
        if tap is None:
            self.error = "needs Accessibility permission"
            self._thread = None
            return
        tap_ref[0] = tap
        src = Quartz.CFMachPortCreateRunLoopSource(None, tap, 0)
        self._loop = Quartz.CFRunLoopGetCurrent()
        Quartz.CFRunLoopAddSource(self._loop, src, Quartz.kCFRunLoopCommonModes)
        Quartz.CGEventTapEnable(tap, True)
        self.active, self.error = True, ""
        Quartz.CFRunLoopRun()
        self.active = False

    # ------------------------------------------------------------- Windows

    def _app_of(self, hwnd) -> str:
        import ctypes
        from ctypes import wintypes
        user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in self._pid_cache:
            return self._pid_cache[pid.value]
        name = ""
        h = kernel32.OpenProcess(0x1000, False, pid.value)
        if h:
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(1024)
            if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                name = os.path.basename(buf.value).lower()
            kernel32.CloseHandle(h)
        result = "premiere" if "premiere" in name else "resolve" if name == "resolve.exe" else ""
        if len(self._pid_cache) > 64:
            self._pid_cache.clear()
        self._pid_cache[pid.value] = result
        return result

    def _run(self):
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        LRESULT = ctypes.c_ssize_t
        HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
        user32.SetWindowsHookExW.restype = wintypes.HHOOK
        user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        user32.CallNextHookEx.restype = LRESULT
        user32.GetForegroundWindow.restype = wintypes.HWND

        class KBDLLHOOKSTRUCT(ctypes.Structure):
            _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD), ("flags", wintypes.DWORD),
                        ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

        VK_V, VK_C, VK_X, VK_CONTROL, VK_SHIFT, VK_MENU = 0x56, 0x43, 0x58, 0x11, 0x10, 0x12
        WM_KEYDOWN, WM_SYSKEYDOWN = 0x0100, 0x0104
        hook_handle = [None]

        def proc(n_code, w_param, l_param):
            try:
                if n_code == 0 and w_param in (WM_KEYDOWN, WM_SYSKEYDOWN) and self.armed_seq is not None:
                    kb = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                    ctrl = user32.GetAsyncKeyState(VK_CONTROL) & 0x8000
                    if kb.vkCode in (VK_C, VK_X) and ctrl:
                        self.armed_seq = None          # copying something else: Hunter's clip is old news
                    elif (kb.vkCode == VK_V and ctrl
                            and not user32.GetAsyncKeyState(VK_MENU) & 0x8000
                            and user32.GetClipboardSequenceNumber() == self.armed_seq):
                        app = self._app_of(user32.GetForegroundWindow())
                        if self._decide(app, bool(user32.GetAsyncKeyState(VK_SHIFT) & 0x8000)):
                            return 1                   # swallow: the editor never sees this Ctrl+V
            except Exception:  # noqa: BLE001 - never let the hook die
                pass
            return user32.CallNextHookEx(hook_handle[0], n_code, w_param, l_param)

        self._proc = HOOKPROC(proc)                    # keep a reference
        self._tid = kernel32.GetCurrentThreadId()
        hook_handle[0] = user32.SetWindowsHookExW(13, self._proc, None, 0)   # WH_KEYBOARD_LL
        # Windows quietly drops a low-level hook that answers too slowly (e.g. while
        # several downloads keep Python busy), so re-install it every 30 seconds.
        user32.SetTimer(None, 0, 30_000, None)
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == 0x0113:                  # WM_TIMER
                user32.UnhookWindowsHookEx(hook_handle[0])
                hook_handle[0] = user32.SetWindowsHookExW(13, self._proc, None, 0)
                continue
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        user32.UnhookWindowsHookEx(hook_handle[0])
