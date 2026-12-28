import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt5.QtWidgets import QApplication

from core.battle_tracker import BattleTracker
from core.database import RocoDatabase
from ui.hud_window import HudWindow, UpdateDialog


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication(sys.argv)


def test_hud_demo_flow(app, tmp_path):
    db = RocoDatabase()
    tr = BattleTracker(db)
    w = HudWindow(db, tr)
    w.show()
    w.register_hotkeys(app)  # offscreen 下应安全跳过
    w.demo_step()  # battle_enter
    w.demo_step()  # 第 1 回合
    assert "岚鸟" in w.en_head.text()
    assert "火神" in w.my_head.text()
    assert any(r.isVisible() for r in w.rows)
    assert w.en_slots[0].text() != ""
    assert w.en_slots[3].text() == ""  # 未释放技能留空白
    assert "速度" in w.en_speed.text()
    # 点击后排：立即刷新
    w.en_roster.clicked.emit(1)
    assert "燃薪虫" in w.en_head.text()
    # 边缘拖拽缩放：拉宽后 refresh 不应重置用户宽度
    w.resize(460, 520)
    w._user_resized = True
    w.refresh()
    assert w.width() == 460
    assert w._edge_at(w.rect().bottomRight()) == "rb"
    assert w._edge_at(w.rect().center()) == ""
    # 字体大小调节
    w.set_font_size(16)
    assert w.font_px == 16 and "18px" in w.en_head.text()
    w.set_font_size(12)
    # 折叠/展开
    w.toggle_collapse()
    assert w.collapsed
    w.toggle_collapse()
    # 手动性格
    tr.set_nature("enemy", tr.active["enemy"], "timid")
    w.refresh()
    # 停止抓包应同步更新状态栏
    w.set_status("监听中 (1 个网卡, 端口 8195)")
    w.stop_capture()
    assert "停止" in w.status_lb.text()
    # 重置
    w.reset_battle()
    assert "等待对局" in w.en_head.text()
    # 截图留档，便于人工检查版式
    w.demo_step(); w.demo_step(); w.demo_step()
    out = tmp_path / "hud.png"
    assert w.grab().save(str(out))
    w.close()


def test_update_dialog_smoke(app, tmp_path):
    db = RocoDatabase()
    dlg = UpdateDialog(db, None)
    dlg.show()
    assert "精灵" in dlg.info_lb.text()
    assert not dlg.adv_box.isVisible()
    dlg._toggle_advanced()
    assert dlg.adv_box.isVisible()
    dlg.pak_edit.setText(r"D:\Games\RocoKingdomWorld\Win64\NRC\Content\Paks")
    assert "Paks" in dlg.pak_edit.text()
    dlg.close()

    html = HudWindow._buffs_html([
        {"id": 20230020, "name": "攻击印记", "n": 2, "scope": "area"},
        {"id": 20580010, "name": "冻结", "n": 1, "scope": "persist"},
        {"id": 20010010, "name": "物攻等级提升", "n": 1, "scope": "temp"},
        {"id": 20010038, "name": "", "n": 1, "scope": "persist"},
    ])
    assert "印·攻击印记×2" in html and "冻结" in html and "物攻等级提升" in html and "固" not in html
