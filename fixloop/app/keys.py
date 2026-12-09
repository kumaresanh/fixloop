"""Store API keys in the Windows user environment, so people never type
environment commands. Values are written, never read back into the UI: the
app only shows whether a key is set."""

from __future__ import annotations

import ctypes
import os

KEYS = [
    ("GROQ_API_KEY", "Groq key"),
    ("GROQ_API_KEY_2", "Groq key (backup)"),
    ("GEMINI_API_KEY", "Gemini key"),
    ("ANTHROPIC_API_KEY", "Anthropic key"),
]


def is_set(name: str) -> bool:
    from ..llm import _user_env
    return bool(_user_env(name))


def save(name: str, value: str | None) -> None:
    """Write (or with None/empty, remove) a user environment variable."""
    if os.name != "nt":
        raise OSError("saving keys is supported on Windows only; set the environment variable instead")
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as k:
        if value:
            winreg.SetValueEx(k, name, 0, winreg.REG_SZ, value.strip())
        else:
            try:
                winreg.DeleteValue(k, name)
            except FileNotFoundError:
                pass
    os.environ.pop(name, None)          # the next read goes to the registry
    # Tell other programs the environment changed (new terminals pick it up).
    try:
        HWND_BROADCAST, WM_SETTINGCHANGE, SMTO_ABORTIFHUNG = 0xFFFF, 0x1A, 0x2
        ctypes.windll.user32.SendMessageTimeoutW(HWND_BROADCAST, WM_SETTINGCHANGE, 0, "Environment",
                                                 SMTO_ABORTIFHUNG, 1000, None)
    except Exception:
        pass
