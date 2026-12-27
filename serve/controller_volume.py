"""Use a volume UUID across boots. Darwin can reassign st_dev on each mount."""
import ctypes
import os
from pathlib import Path
import re
import struct
import sys

O_EVTONLY = 0x8000
O_NOFOLLOW_ANY = 0x20000000


def valid_uuid(value: object) -> bool:
    return type(value) is str and value != "0" * 32 and re.fullmatch("[0-9a-f]{32}", value) is not None


def volume_uuid(path: Path, info: os.stat_result) -> str:
    """Query the exact file or directory observed by the caller without following links."""
    if sys.platform != "darwin":
        raise ValueError("expected a macOS volume")
    get = ctypes.CDLL(None).fgetattrlist
    get.argtypes = (ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_ulong)
    get.restype = ctypes.c_int
    request = struct.pack("=HH5I", 5, 0, 0, 0x80040000, 0, 0, 0)  # ATTR_VOL_INFO | ATTR_VOL_UUID
    out = ctypes.create_string_buffer(20)
    fd = os.open(path, O_EVTONLY | os.O_NONBLOCK | O_NOFOLLOW_ANY)
    try:
        if not os.path.samestat(os.fstat(fd), info) or get(fd, request, out, len(out), 0) != 0:
            raise ValueError("cannot verify volume identity")
        length, value = struct.unpack("=I16s", out.raw)
        if length != len(out) or not any(value):
            raise ValueError("invalid volume UUID")
        return value.hex()
    finally:
        os.close(fd)
