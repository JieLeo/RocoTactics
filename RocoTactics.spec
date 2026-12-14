# -*- mode: python ; coding: utf-8 -*-
"""RocoTactics PyInstaller 打包配置：在同一便携目录下生成 GUI 主程序与 CLI 更新器，共享 _internal/ 运行时。"""
from pathlib import Path
from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).resolve()
RKPP_DIR = ROOT / "capture" / "rkpp"

RKPP_MODULES = [
    "Data",
    "rkpp_analysis",
    "rkpp_analyzer",
    "rkpp_codec",
    "rkpp_io",
    "rkpp_network",
    "rkpp_opcode_payload",
    "rkpp_proto",
    "rkpp_proto_battle",
    "rkpp_proto_core",
]

HIDDEN_IMPORTS = (
    RKPP_MODULES
    + [
        "Crypto.Cipher.AES",
        "google.protobuf.descriptor_pb2",
        "msgpack",
        "scapy.all",
        "scapy.arch.windows",
        "scapy.layers.inet",
        "scapy.layers.inet6",
        "scapy.layers.l2",
        "scapy.sendrecv",
        "scapy.utils",
    ]
    + collect_submodules("core")
    + collect_submodules("ui")
    + collect_submodules("capture")
)

EXCLUDES = [
    "pytest",
    "_pytest",
    "tkinter",
    "matplotlib",
    "scipy",
    "PIL",
]

block_cipher = None

a_gui = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT), str(RKPP_DIR)],
    binaries=[],
    datas=[],
    hiddenimports=HIDDEN_IMPORTS,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDES,
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

a_cli = Analysis(
    [str(ROOT / "scripts" / "update_data.py")],
    pathex=[str(ROOT), str(RKPP_DIR)],
    binaries=[],
    datas=[],
    hiddenimports=[
        "core.updater",
        "core.bin_decoder",
        "core.paths",
        "core.constants",
        "core.database",
        "google.protobuf.descriptor_pb2",
        "msgpack",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDES + ["PyQt5", "scapy"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz_gui = PYZ(a_gui.pure, a_gui.zipped_data, cipher=block_cipher)
exe_gui = EXE(
    pyz_gui,
    a_gui.scripts,
    [],
    exclude_binaries=True,
    name="RocoTactics",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
)

pyz_cli = PYZ(a_cli.pure, a_cli.zipped_data, cipher=block_cipher)
exe_cli = EXE(
    pyz_cli,
    a_cli.scripts,
    [],
    exclude_binaries=True,
    name="RocoTacticsUpdater",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
)

coll = COLLECT(
    exe_gui,
    a_gui.binaries,
    a_gui.zipfiles,
    a_gui.datas,
    exe_cli,
    a_cli.binaries,
    a_cli.zipfiles,
    a_cli.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="RocoTactics",
)
