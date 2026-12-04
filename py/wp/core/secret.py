"""
用 Windows 当前账户加密 / 解密一段文字（DPAPI），和 C# 版工作台的 Secret 完全一样：
UTF-8 → CryptProtectData（不加额外熵、当前用户）→ Base64。所以两个版本的设置文件互相读得懂。
换一个 Windows 账户或换一台电脑就解不开（解不开时当作空的，和 C# 版一样）。
"""
import base64
import ctypes
from ctypes import wintypes


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data: bytes):
    buf = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _take(blob: _Blob) -> bytes:
    try:
        return ctypes.string_at(blob.pbData, blob.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(blob.pbData)


CRYPTPROTECT_UI_FORBIDDEN = 0x1

_cache = {}     # 解密的结果（可以丢：重新载入后重新解）


def protect(plain: str) -> str:
    if not plain:
        return ""
    data_in, keep = _blob(plain.encode("utf-8"))
    data_out = _Blob()
    if not ctypes.windll.crypt32.CryptProtectData(ctypes.byref(data_in), None, None, None, None,
                                                   CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(data_out)):
        raise OSError("加密失败（CryptProtectData）")
    stored = base64.b64encode(_take(data_out)).decode("ascii")
    _cache[stored] = plain
    return stored


def unprotect(stored: str) -> str:
    if not stored:
        return ""
    if stored in _cache:
        return _cache[stored]
    try:
        raw = base64.b64decode(stored)
        data_in, keep = _blob(raw)
        data_out = _Blob()
        if not ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(data_in), None, None, None, None,
                                                         CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(data_out)):
            return ""
        plain = _take(data_out).decode("utf-8")
    except Exception:
        return ""
    _cache[stored] = plain
    return plain


def get(obj: dict, name: str) -> str:
    """读一个加密保存的字段：get(ai, "ApiKey") 读的是 ai["ApiKeyProtected"]。"""
    return unprotect(obj.get(name + "Protected") or "")


def put(obj: dict, name: str, value: str):
    """写一个加密保存的字段：put(ai, "ApiKey", "sk-...") 写进 ai["ApiKeyProtected"]。"""
    obj[name + "Protected"] = protect(value or "")
