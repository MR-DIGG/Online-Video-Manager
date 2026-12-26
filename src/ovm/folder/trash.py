"""Recoverable delete."""

import os
import shutil

from ..util import IS_WINDOWS


def send_to_trash(path):
    """Windows: the real Recycle Bin (undoable via Explorer). Elsewhere: a
    _OVM_TRASH folder next to the file."""
    if IS_WINDOWS:
        import ctypes
        from ctypes import wintypes

        class SHFILEOPSTRUCTW(ctypes.Structure):
            _fields_ = [("hwnd", wintypes.HWND),
                        ("wFunc", ctypes.c_uint),
                        ("pFrom", ctypes.c_wchar_p),
                        ("pTo", ctypes.c_wchar_p),
                        ("fFlags", ctypes.c_ushort),
                        ("fAnyOperationsAborted", wintypes.BOOL),
                        ("hNameMappings", ctypes.c_void_p),
                        ("lpszProgressTitle", ctypes.c_wchar_p)]

        FO_DELETE = 3
        FOF_ALLOWUNDO, FOF_NOCONFIRMATION, FOF_SILENT = 0x40, 0x10, 0x4
        # Some drives have no Recycle Bin. Without this flag Windows would
        # delete the file for good there without asking.
        FOF_WANTNUKEWARNING = 0x4000
        op = SHFILEOPSTRUCTW()
        op.wFunc = FO_DELETE
        op.pFrom = os.path.abspath(path) + "\0"   # double-null terminated
        op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_WANTNUKEWARNING
        res = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        if res != 0 or op.fAnyOperationsAborted:
            raise OSError(f"Recycle Bin refused the file (code {res})")
    else:
        trash = os.path.join(os.path.dirname(path), "_OVM_TRASH")
        os.makedirs(trash, exist_ok=True)
        dest = os.path.join(trash, os.path.basename(path))
        stem, ext = os.path.splitext(dest)
        i = 1
        while os.path.exists(dest):
            dest = f"{stem} ({i}){ext}"
            i += 1
        shutil.move(path, dest)
