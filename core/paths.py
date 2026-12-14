"""统一路径解析：同时兼容源码运行与 PyInstaller 便携打包发布模式。

在便携发布目录中，所有可写运行态目录（data/、Key/、logs/、tools/、capture/rkpp/）
均位于可执行文件同级目录，确保解压到任意路径后更新、密钥、日志均可正常持久化。
"""
from __future__ import annotations

import sys
from pathlib import Path


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_root() -> Path:
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def resource_root() -> Path:
    if is_frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass)
    return app_root()


def data_dir() -> Path:
    return app_root() / "data"


def db_path() -> Path:
    p = data_dir() / "roco_lite.sqlite"
    if p.exists():
        return p
    alt = resource_root() / "data" / "roco_lite.sqlite"
    return alt if alt.exists() else p


def config_path() -> Path:
    return data_dir() / "update_config.json"


def rkpp_dir() -> Path:
    return app_root() / "capture" / "rkpp"


def rkpp_db_path() -> Path:
    p = rkpp_dir() / "rkpp_data.sqlite"
    if p.exists():
        return p
    alt = resource_root() / "capture" / "rkpp" / "rkpp_data.sqlite"
    return alt if alt.exists() else p


def key_dir() -> Path:
    return app_root() / "Key"


def log_path() -> Path:
    return app_root() / "logs" / "capture.log"


def tools_dir() -> Path:
    return app_root() / "tools"


def unpacker_exe() -> Path:
    for base in (tools_dir(), resource_root() / "tools"):
        cand = base / "NrcUnpack.exe"
        if cand.exists():
            return cand
    return tools_dir() / "NrcUnpack.exe"


def unpack_cache_dir() -> Path:
    return data_dir() / "unpack_cache"
