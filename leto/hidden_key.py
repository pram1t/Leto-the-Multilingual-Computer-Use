"""Keeps the talk key from other apps while Leto works in them.

That key is Ctrl or Alt: an app that sees it held takes the letters Leto is typing for shortcuts, and loses them.
Only this one key is held back, only during a request; the hook is not there otherwise.
"""
from __future__ import annotations

import ctypes
import logging
import threading
from ctypes import wintypes

log = logging.getLogger(__name__)
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
LRESULT = ctypes.c_ssize_t
_HOOK = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
user32.SetWindowsHookExW.argtypes = [ctypes.c_int, _HOOK, wintypes.HINSTANCE, wintypes.DWORD]
user32.SetWindowsHookExW.restype = wintypes.HANDLE
user32.CallNextHookEx.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
user32.CallNextHookEx.restype = LRESULT
user32.UnhookWindowsHookEx.argtypes = [wintypes.HANDLE]
user32.GetAsyncKeyState.restype = ctypes.c_short
user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE
_KEYBOARD_LL, _WAKE, _QUIT = 13, 0x8001, 0x0012
_UP = 0x80


class _KEY(ctypes.Structure):
    _fields_ = [("vk", wintypes.DWORD), ("scan", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]


class HiddenKey:
    def __init__(self, vk: int) -> None:
        self._vk = vk
        self._wanted = 0
        self._held = False
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._set = threading.Event()
        self._thread = threading.Thread(target=self._run, name="hidden-key", daemon=True)
        self._thread.start()
        self._ready.wait(2)

    def hide(self, on: bool) -> None:
        """Counted: as many False as True."""
        with self._lock:
            self._wanted += 1 if on else -1
        self._set.clear()
        user32.PostThreadMessageW(self._thread.native_id, _WAKE, 0, 0)
        if on:
            self._set.wait(0.3)

    def shown(self) -> bool:
        """Down where every app sees it."""
        return bool(user32.GetAsyncKeyState(self._vk) & 0x8000)

    def down(self) -> bool:
        if self.shown():
            self._held = False  # Windows had dropped the hook, or it went down before
            return True
        return self._held

    def close(self) -> None:
        user32.PostThreadMessageW(self._thread.native_id, _QUIT, 0, 0)
        self._thread.join(timeout=1)

    def _run(self) -> None:
        hook = None

        def look(code: int, message: int, data: int) -> int:
            if code == 0:
                key = ctypes.cast(data, ctypes.POINTER(_KEY)).contents
                if key.vk == self._vk:
                    if key.flags & _UP:
                        if self._held:
                            self._held = False
                            user32.PostThreadMessageW(self._thread.native_id, _WAKE, 0, 0)
                            return 1
                    elif self._held or (self._wanted > 0 and not self.shown()):
                        self._held = True
                        return 1
            return user32.CallNextHookEx(None, code, message, data)

        procedure = _HOOK(look)
        message = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(message), None, 0, 0, 0)  # gives this thread its message queue
        self._ready.set()
        while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            if message.message != _WAKE:
                continue
            needed = self._wanted > 0 or self._held  # its release must not reach an app that never saw it go down
            if needed and not hook:
                hook = user32.SetWindowsHookExW(_KEYBOARD_LL, procedure, kernel32.GetModuleHandleW(None), 0)
                if not hook:
                    log.warning("cannot keep the talk key from other apps: %s", ctypes.get_last_error())
            elif not needed and hook:
                user32.UnhookWindowsHookEx(hook)
                hook = None
            self._set.set()
        if hook:
            user32.UnhookWindowsHookEx(hook)
