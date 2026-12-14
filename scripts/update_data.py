"""数据更新命令行入口（同时兼容源码运行与打包后的 RocoTacticsUpdater.exe）。

示例：
  update.bat --status
  update.bat --paks "D:\\Games\\RocoKingdomWorld\\Win64\\NRC\\Content\\Paks"
  update.bat --one-click --paks "D:\\Games\\RocoKingdomWorld\\Win64\\NRC\\Content\\Paks"
  update.bat --usage-json pokedex_800_pvp_usage.json
  update.bat --auth-dir path/to/parsed
  update.bat --api-usage --token <YOUR_TOKEN>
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
    ap.add_argument("--usage-json", default=None, help="导入本地 PvP 热门配招/性格统计 JSON")
    ap.add_argument("--auth-dir", default=None, help="导入本地已解包目录（Bin 目录或 petbase/skill JSON 目录）")
    ap.add_argument("--api-usage", action="store_true", help="同时从在线 PvP 统计接口拉取热门配招")
    ap.add_argument("--endpoint", default=None, help="自定义 PvP 统计接口地址")
    ap.add_argument("--token", default="", help="接口鉴权 Token（可选，默认读取已保存配置）")
    ap.add_argument("--limit", type=int, default=0, help="仅测试拉取前 N 只精灵（0=全部）")
    args = ap.parse_args(argv)

    cfg = updater.load_update_config()
    if not any((args.status, args.one_click, args.paks, args.usage_json, args.auth_dir, args.api_usage)):
        args.status = True

    if args.paks or args.one_click:
        pak_src = args.paks or cfg.get("paks_path") or ""
        aes = args.aes or cfg.get("aes_key") or ""
        ep = args.endpoint or cfg.get("endpoint") or updater.DEFAULT_USAGE_API
        tok = args.token or cfg.get("token") or ""
        sync_usage = bool(args.api_usage or (args.one_click and cfg.get("sync_usage")))

        if pak_src:
            updater.save_update_config({
                "paks_path": pak_src,
                "aes_key": aes,
                "endpoint": ep,
                "token": tok,
                "sync_usage": sync_usage,
            })

        def on_status(msg: str) -> None:
            print(f"[*] {msg}", flush=True)

        def on_prog(i: int, total: int) -> None:
            if total > 0 and (i == total or i % 100 == 0):
                print(f"    进度 {i}/{total}", flush=True)

        res = updater.one_click_update(
            paks_path=pak_src,
            aes_key=aes,
            sync_usage=sync_usage,
            endpoint=ep,
            token=tok,
            usage_json=args.usage_json or "",
            force_unpack=args.force,
            on_progress=on_prog,
            on_status=on_status,
        )
        if not res["ok"]:
            print(f"更新失败：{res['error']}")
            return 1
        if res["pak"]:
            p = res["pak"]
            print(
                f"Pak 同步完成：挂载 {p['mounted_vfs']} 包 | "
                f"精灵 {p['pets']} / 技能 {p['skills']} / Buff {p['buffs']} | "
                f"协议库实体 {p['rkpp_entities']} / 消息 {p['proto_messages']}"
            )
        if res["usage"] and not res["usage"].get("error"):
            print(f"热门配招同步完成：更新 {res['usage']['updated']} 只精灵")
        for w in res["warnings"]:
            print(f"[警告] {w}")
    else:
        if args.usage_json:
            r = updater.import_usage_json(args.usage_json)
            print(f"已导入热门配招统计：{r['updated']} 只精灵")

        if args.auth_dir:
            r = updater.import_authority_dir(args.auth_dir)
            extra = f" | 协议库实体 {r['rkpp_entities']}" if "rkpp_entities" in r else ""
            print(f"已导入基础表：精灵 {r['pets']} / 技能 {r['skills']} / Buff {r['buffs']}{extra}")

        if args.api_usage:
            ep = args.endpoint or cfg.get("endpoint") or updater.DEFAULT_USAGE_API
            tok = args.token or cfg.get("token") or ""
            pet_ids = None
            if args.limit > 0:
                import sqlite3
                db = sqlite3.connect(str(paths.db_path()))
                pet_ids = [r[0] for r in db.execute("SELECT pet_id FROM pvp_usage ORDER BY pet_id LIMIT ?", (args.limit,))]
                db.close()

            def prog(i: int, total: int) -> None:
                if i == total or i % 20 == 0:
                    print(f"进度 {i}/{total}", flush=True)

            r = updater.fetch_pvp_usage_api(endpoint=ep, token=tok, pet_ids=pet_ids, on_progress=prog)
            if r["error"]:
                print(f"更新失败：{r['error']}")
                return 1
            print(f"在线更新完成：成功 {r['updated']} / 跳过 {r['skipped']} / 失败 {r['failed']}")

    if args.status:
        s = updater.db_summary()
        print(f"数据库路径：{paths.db_path()}")
        print(f"解包工具：{paths.unpacker_exe()}（{'就绪' if paths.unpacker_exe().is_file() else '缺失'}）")
        print(f"数据库统计：精灵 {s['pets']} | 技能 {s['skills']} | Buff {s['buffs']} | 热门配招 {s['pvp_usage']}")
        print(f"元数据：{s['meta']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
