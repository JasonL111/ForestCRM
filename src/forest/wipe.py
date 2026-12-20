"""Overwrite a buffer of private bytes (recorded audio) with zeros.

Python cannot promise that no other copy of the data ever existed, so this is
one part of keeping speech short-lived: the audio is recorded straight into one
bytearray made to its full size, every copy forest makes of it is another
bytearray, and each one is wiped as soon as it is no longer needed.
"""

from __future__ import annotations

import ctypes


def wipe(buf: bytearray) -> None:
    n = len(buf)
    if n:
        view = (ctypes.c_char * n).from_buffer(buf)
        try:
            ctypes.memset(view, 0, n)
        finally:
            del view
