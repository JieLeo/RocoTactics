"""一键构建 RocoTactics 可发布便携版本（Windows x64）。

产出：
- release/RocoTactics/                 可直接运行的绿色便携目录（含 RocoTactics.exe、RocoTacticsUpdater.exe、tools/NrcUnpack.exe、内置数据库与中文启动脚本）
- release/RocoTactics-win64-v<ver>.zip 可直接分发的发布压缩包
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import zipfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_VERSION = "1.1.0"

BAT_ADMIN_CAPTURE = """@echo off
chcp 65001 >nul
setlocal
net session >nul 2>&1
if %errorlevel% neq 0 (
    echo 正在申请管理员权限以启用实时抓包...
    powershell -NoProfile -Command "Start-Process -FilePath '%~dp0RocoTactics.exe' -ArgumentList '--auto-capture' -Verb RunAs"
    exit /b 0
)
start "" "%~dp0RocoTactics.exe" --auto-capture
"""

BAT_DEMO = """@echo off
chcp 65001 >nul
start "" "%~dp0RocoTactics.exe" --demo
"""

BAT_UPDATE = """@echo off
chcp 65001 >nul
setlocal
if "%~1"=="" (
    echo ============================================
    echo   RocoTactics 本地数据一键更新工具
    echo ============================================
    echo.
    "%~dp0RocoTacticsUpdater.exe" --status
    echo.
    set /p PAKS="请输入本地游戏安装目录或 Paks 目录（直接回车则按上次保存路径更新）: "
    if defined PAKS (
        "%~dp0RocoTacticsUpdater.exe" --one-click --paks "%PAKS%" --status
    ) else (
        "%~dp0RocoTacticsUpdater.exe" --one-click --status
    )
    echo.
    pause
) else (
    "%~dp0RocoTacticsUpdater.exe" %*
)
"""


def _run(cmd: list[str], cwd: Path = ROOT, env: dict[str, str] | None = None) -> None:
    print(f">>> {' '.join(str(c) for c in cmd)}", flush=True)
    subprocess.run(cmd, cwd=str(cwd), env=env, check=True)


def build_release(version: str = DEFAULT_VERSION, skip_zip: bool = False) -> Path:
    unpacker = ROOT / "tools" / "NrcUnpack.exe"
    if not unpacker.is_file():
        raise FileNotFoundError(
            f"缺少 {unpacker}！请先编译发布 tools/nrc_unpack_src 为 tools/NrcUnpack.exe。"
        )
    lite_db = ROOT / "data" / "roco_lite.sqlite"
    rkpp_db = ROOT / "capture" / "rkpp" / "rkpp_data.sqlite"
    for req in (lite_db, rkpp_db):
        if not req.is_file():
            raise FileNotFoundError(f"缺少必需内置数据库：{req}")

    dist_root = ROOT / "release"
    work_root = ROOT / "build" / "pyinstaller"
    app_dir = dist_root / "RocoTactics"

    if app_dir.exists():
        shutil.rmtree(app_dir)
    work_root.mkdir(parents=True, exist_ok=True)
    dist_root.mkdir(parents=True, exist_ok=True)

    # 1. PyInstaller 打包 GUI + CLI 双入口共享 _internal/
    _run([
        sys.executable, "-m", "PyInstaller",
        "--noconfirm",
        "--clean",
        "--distpath", str(dist_root),
        "--workpath", str(work_root),
        str(ROOT / "RocoTactics.spec"),
    ])

    # 2. 复制运行时可写数据、解包工具与文档到便携根目录
    (app_dir / "data").mkdir(parents=True, exist_ok=True)
    (app_dir / "capture" / "rkpp").mkdir(parents=True, exist_ok=True)
    (app_dir / "tools").mkdir(parents=True, exist_ok=True)
    (app_dir / "Key").mkdir(parents=True, exist_ok=True)
    (app_dir / "logs").mkdir(parents=True, exist_ok=True)

    shutil.copy2(lite_db, app_dir / "data" / "roco_lite.sqlite")
    shutil.copy2(rkpp_db, app_dir / "capture" / "rkpp" / "rkpp_data.sqlite")
    shutil.copy2(unpacker, app_dir / "tools" / "NrcUnpack.exe")

    # 如本地已有缓存好的 Oodle / zlib-ng 原生库，一并附带以支持离线首次解包
    for dll_name in ("oo2core_9_win64.dll", "zlib-ng2.dll"):
        for cand in (
            ROOT / "tools" / dll_name,
            ROOT / "data" / "unpack_cache" / "native" / dll_name,
            Path.home() / ".cache" / "nrc-unpack" / dll_name,
        ):
            if cand.is_file():
                shutil.copy2(cand, app_dir / "tools" / dll_name)
                break

    for doc in ("README.md", "操作指南.md"):
        src = ROOT / doc
        if src.is_file():
            shutil.copy2(src, app_dir / doc)

    (app_dir / "启动_管理员抓包.bat").write_text(BAT_ADMIN_CAPTURE, encoding="utf-8")
    (app_dir / "启动_演示模式.bat").write_text(BAT_DEMO, encoding="utf-8")
    (app_dir / "一键更新数据.bat").write_text(BAT_UPDATE, encoding="utf-8")
    (app_dir / "VERSION.txt").write_text(
        f"RocoTactics v{version}\n"
        f"Built: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
        f"Platform: win-x64 (self-contained)\n",
        encoding="utf-8",
    )

    # 3. 验证打包产物可独立运行（不依赖任何外部 Python/.NET 环境）
    print(">>> 验证打包产物...", flush=True)
    clean_env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME")}
    _run([str(app_dir / "RocoTacticsUpdater.exe"), "--status"], cwd=app_dir, env=clean_env)
    _run([str(app_dir / "tools" / "NrcUnpack.exe"), "--help"], cwd=app_dir, env=clean_env)

    # 4. 压缩为发布 zip
    if not skip_zip:
        zip_path = dist_root / f"RocoTactics-win64-v{version}.zip"
        if zip_path.exists():
            zip_path.unlink()
        print(f">>> 打包发布压缩包：{zip_path}", flush=True)
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for item in sorted(app_dir.rglob("*")):
                if item.is_file():
                    arcname = Path("RocoTactics") / item.relative_to(app_dir)
                    zf.write(item, arcname.as_posix())
        print(f"OK 发布压缩包生成完成：{zip_path} ({zip_path.stat().st_size / (1024 * 1024):.1f} MB)")

    print(f"OK 便携发布目录：{app_dir}")
    return app_dir


def main() -> int:
    ap = argparse.ArgumentParser(description="构建 RocoTactics Windows 可发布版本")
    ap.add_argument("--version", default=DEFAULT_VERSION, help="发布版本号")
    ap.add_argument("--no-zip", action="store_true", help="只产出便携目录，不打包 zip")
    args = ap.parse_args()
    build_release(version=args.version, skip_zip=args.no_zip)
    return 0


if __name__ == "__main__":
    sys.exit(main())
