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


def test_counter_preview_ui(app, tmp_path):
    db = RocoDatabase()
    tr = BattleTracker(db)
    w = HudWindow(db, tr)
    w.show()
    tr.set_pet("my", 0, db.find_pet("火神"))
    tr.set_pet("enemy", 0, db.find_pet("火神"))
    tr.set_active("my", 0)
    tr.set_active("enemy", 0)
    # 我方携带：偷袭(双值)、虫击(双值+克制变化)、硬门(变化/应对)、火焰箭(单值)
    tr.active_pet("my").skills = [7020490, 7130150, 7140180, 7040370]
    # 敌方已暴露：偷袭、虫击、硬门
    tr.active_pet("enemy").skills = [7020490, 7130150, 7140180]
    w.refresh()

    # 我方 4 行：前 3 行显示“应”双值，第 4 行保持单值
    assert "应" in w.rows[0].dmg.text() and "<br>" in w.rows[0].ko.text()
    assert "×0.5" in w.rows[1].eff.text() and "×1" in w.rows[1].eff.text()
    assert "无视系别抵抗" in w.rows[1].toolTip()
    assert "变化技能" in w.rows[2].dmg.text() and "应" in w.rows[2].dmg.text()
    assert "应" not in w.rows[3].dmg.text()

    # 敌方槽位与威胁栏同样包含“应”双值
    assert "应" in w.en_slots[0].text() and "应对时预计伤害" in w.en_slots[0].toolTip()
    assert "应" in w.en_slots[1].text() and "无视系别抵抗" in w.en_slots[1].toolTip()
    assert "变化" in w.en_slots[2].text() and "应" in w.en_slots[2].text()
    assert "应" in w.threat_lb.text()

    out = tmp_path / "hud_counter.png"
    assert w.grab().save(str(out))
    w.close()


def test_indirect_and_starfall_ui(app, tmp_path):
    db = RocoDatabase()
    tr = BattleTracker(db)
    w = HudWindow(db, tr)
    w.show()
    tr.set_pet("my", 0, db.find_pet("火神"))
    grass_pet = next(p for p in db.pets.values() if db.is_playable_pet(p) and p.types == ("草",))
    tr.set_pet("enemy", 0, grass_pet)
    tr.set_active("my", 0)
    tr.set_active("enemy", 0)
    me, en = tr.active_pet("my"), tr.active_pet("enemy")
    en.max_hp = en.cur_hp = 300
    en.buffs[20070010] = 2  # 中毒
    en.buffs[20940010] = 4  # 星陨 4 层
    en.buffs[20011586] = 1  # 引电 1 层
    me.skills = [7040370, 7190220, 7190520, 7020490]  # 火焰箭(引爆)、空间压迫(幻不引爆)、引力偏转(应对星陨)、偷袭(应对+引爆)
    en.skills = [7020490]
    me.buffs[20940010] = 3  # 我方也挂星陨，验证敌方 Chip 的 ✦ 标识
    w.refresh()

    assert w.en_eor.isVisible() and "回合末" in w.en_eor.text() and "引电1/2" in w.en_eor.text()
    assert "+星" in w.rows[0].dmg.text() and "星陨(4层)" in w.rows[0].toolTip()
    assert "+星" not in w.rows[1].dmg.text()  # 幻系不引爆
    assert "变化技能" in w.rows[2].dmg.text() and "应" in w.rows[2].dmg.text()  # 引力偏转应对触发星陨
    assert "+星" in w.rows[3].dmg.text() and "应" in w.rows[3].dmg.text()
    assert "✦" in w.en_slots[0].text() and "星陨" in w.en_slots[0].toolTip()

    out = tmp_path / "hud_indirect.png"
    assert w.grab().save(str(out))
    w.close()
