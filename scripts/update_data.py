"""数据更新命令行入口（同时兼容源码运行与打包后的 RocoTacticsUpdater.exe）。

示例：
  update.bat --status
  update.bat --paks "D:\\Games\\RocoKingdomWorld\\Win64\\NRC\\Content\\Paks"
  update.bat --one-click --paks "D:\\Games\\RocoKingdomWorld\\Win64\\NRC\\Content\\Paks"
  update.bat --auth-dir path/to/parsed
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import paths, updater  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    if sys.platform == "win32":
        for _stream in (sys.stdout, sys.stderr):
            if _stream and hasattr(_stream, "reconfigure"):
                try:
                    _stream.reconfigure(encoding="utf-8", errors="replace")
                except Exception:
                    pass
    ap = argparse.ArgumentParser(description="RocoTactics 本地数据库一键更新入口")
    ap.add_argument("--status", action="store_true", help="查看当前本地数据库统计与更新时间")
    ap.add_argument("--one-click", action="store_true", help="按已保存或命令行提供的参数执行一键更新")
    ap.add_argument("--paks", default=None, help="本地游戏 Paks 目录（或游戏安装目录 / .apk 文件）")
    ap.add_argument("--aes", default="", help="自定义 AES 密钥（留空使用内置当前版本密钥）")
    ap.add_argument("--force", action="store_true", help="强制重新解包（忽略增量缓存）")
    ap.add_argument("--auth-dir", default=None, help="导入本地已解包目录（Bin 目录或 petbase/skill JSON 目录）")
    args = ap.parse_args(argv)

    cfg = updater.load_update_config()
    if not any((args.status, args.one_click, args.paks, args.auth_dir)):
        args.status = True

    if args.paks or args.one_click:
        pak_src = args.paks or cfg.get("paks_path") or ""
        aes = args.aes or cfg.get("aes_key") or ""
        if pak_src:
            updater.save_update_config({"paks_path": pak_src, "aes_key": aes})

        def on_status(msg: str) -> None:
            print(f"[*] {msg}", flush=True)

        def on_prog(i: int, total: int) -> None:
            if total > 0 and (i == total or i % 100 == 0):
                print(f"    进度 {i}/{total}", flush=True)

        res = updater.one_click_update(
            paks_path=pak_src,
            aes_key=aes,
            force_unpack=args.force,
            on_progress=on_prog,
            on_status=on_status,
        )
        if not res["ok"]:
            print(f"更新失败：{res['error']}")
            return 1
        p = res["pak"]
        print(
            f"Pak 同步完成：挂载 {p['mounted_vfs']} 包 | "
            f"精灵 {p['pets']} / 技能 {p['skills']} / Buff {p['buffs']} | "
            f"协议库实体 {p['rkpp_entities']} / 消息 {p['proto_messages']}"
        )
        for w in res["warnings"]:
            print(f"[警告] {w}")
    elif args.auth_dir:
        r = updater.import_authority_dir(args.auth_dir)
        extra = f" | 协议库实体 {r['rkpp_entities']}" if "rkpp_entities" in r else ""
        print(f"已导入基础表：精灵 {r['pets']} / 技能 {r['skills']} / Buff {r['buffs']}{extra}")

    if args.status:
        s = updater.db_summary()
        print(f"数据库路径：{paths.db_path()}")
        print(f"解包工具：{paths.unpacker_exe()}（{'就绪' if paths.unpacker_exe().is_file() else '缺失'}）")
        print(f"数据库统计：精灵 {s['pets']} | 技能 {s['skills']} | Buff {s['buffs']}")
        print(f"元数据：{s['meta']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
