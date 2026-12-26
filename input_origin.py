"""Size and origin of the extra-info field shared by SendInput and the hooks."""
import ctypes
import secrets

ULONG_PTR = ctypes.c_size_t
# Nonzero per-process cookie. This prevents feedback, not a security boundary.
# Use the native ULONG_PTR width, including on 32-bit Python.
VOICE_TYPE_INPUT = secrets.randbits(ctypes.sizeof(ULONG_PTR) * 8) or 1


def is_own_input(data: object) -> bool:
    # pynput exposes c_void_p as an int or None. Never dereference this value.
    return getattr(data, "dwExtraInfo", None) == VOICE_TYPE_INPUT
