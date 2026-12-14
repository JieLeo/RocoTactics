"""RocoTactics 入口。"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    ap = argparse.ArgumentParser(description="洛克王国世界 轻量 PVP 助手")
    ap.add_argument("--demo", action="store_true", help="启动后自动播放演示对局")
    ap.add_argument("--auto-capture", action="store_true", help="启动后自动开始实时抓包")
    ap.add_argument("--iface", default=None, help="指定抓包网卡名")
    ap.add_argument("--port", type=int, default=8195, help="游戏服务端口")
    ap.add_argument("--pcap", default=None, help="离线回放 pcap 文件")
    args = ap.parse_args()

    from PyQt5.QtWidgets import QApplication
    from core import paths
    from core.battle_tracker import BattleTracker
    from core.database import RocoDatabase
    from ui.hud_window import HudWindow

    db_path = paths.db_path()
    if not db_path.exists():
        print(f"缺少数据库 {db_path}，请先运行更新程序或 build_data.py")
        return 1

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(True)
    db = RocoDatabase(db_path)
    tracker = BattleTracker(db)
    win = HudWindow(db, tracker)
    geo = app.primaryScreen().availableGeometry()
    win.move(geo.right() - win.width() - 20, geo.top() + 60)
    win.show()
    win.register_hotkeys(app)
    if args.demo:
        win.demo_auto()
    elif args.pcap:
        win.capture.start_pcap(args.pcap, port=args.port)
    elif args.auto_capture:
        win.capture.start_live(args.iface, args.port)
    return app.exec_()


if __name__ == "__main__":
    sys.exit(main())
