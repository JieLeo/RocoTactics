"""透明置顶 HUD 浮窗。"""
from __future__ import annotations

import ctypes
import sys
import threading
from ctypes import wintypes

from PyQt5.QtCore import QAbstractNativeEventFilter, QEvent, QPoint, QRect, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QIcon, QPainter, QPixmap
from PyQt5.QtWidgets import (QAction, QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog,
                             QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QMenu, QProgressBar,
                             QPushButton, QSlider, QSystemTrayIcon, QToolButton, QVBoxLayout, QWidget, QWidgetAction)

from capture.demo_replay import DemoBattle
from capture.rkpp_adapter import CaptureService
from core import paths, updater
from core.battle_tracker import BattleTracker
from core.constants import NATURES, STAT_LABEL
from core.database import RocoDatabase
from . import styles
from .widgets import Chip, DamageRow, HpBar, RosterStrip, type_html

WM_HOTKEY = 0x0312
VK_F8, VK_F9 = 0x77, 0x78


class _HotkeyFilter(QAbstractNativeEventFilter):
    def __init__(self, cb):
        super().__init__()
        self.cb = cb

    def nativeEventFilter(self, eventType, message):
        if eventType == b"windows_generic_MSG":
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == WM_HOTKEY:
                self.cb(int(msg.wParam))
                return True, 0
        return False, 0


class PetPicker(QDialog):
    def __init__(self, db: RocoDatabase, title: str, parent=None):
        super().__init__(parent)
        self.db = db
        self.setWindowTitle(title)
        self.setStyleSheet(styles.QSS)
        lay = QVBoxLayout(self)
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("输入精灵名称搜索…")
        self.lst = QListWidget()
        self.slot = QComboBox()
        self.slot.addItems([f"位置 {i + 1}" for i in range(6)])
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        for w in (self.edit, self.lst, self.slot, bb):
            lay.addWidget(w)
        self.edit.textChanged.connect(self._search)
        self.lst.itemDoubleClicked.connect(lambda _: self.accept())
        self._search("")
        self.resize(300, 380)

    def _search(self, text):
        self.lst.clear()
        pets = self.db.search_pets(text, 60)
        for p in pets:
            same_name_cnt = sum(
                1 for x in self.db.pets_by_name.get(p.name, ())
                if self.db.is_playable_pet(x)
            )
            label = f"{p.name}（{p.form}）" if (p.form and same_name_cnt > 1) else p.name
            self.lst.addItem(f"{label}  [{'/'.join(p.types)}]  #{p.id}")
            self.lst.item(self.lst.count() - 1).setData(Qt.UserRole, p.id)

    def result_pet(self):
        it = self.lst.currentItem()
        return (self.db.get_pet(it.data(Qt.UserRole)), self.slot.currentIndex()) if it else (None, 0)


class UpdateDialog(QDialog):
    """数据更新入口：手动填入本地游戏 Pak 路径后一键解包并更新基础表与协议库，更新后热重载。"""
    sig_prog = pyqtSignal(int, int)
    sig_status = pyqtSignal(str)
    sig_done = pyqtSignal(dict)

    def __init__(self, db: RocoDatabase, on_updated, parent=None):
        super().__init__(parent)
        self.db, self.on_updated = db, on_updated
        self._cancel = False
        self._running = False
        self.setWindowTitle("一键更新本地数据")
        self.setStyleSheet(styles.QSS)
        self.setMinimumWidth(480)

        lay = QVBoxLayout(self)
        lay.setSpacing(8)
        self.info_lb = QLabel("")
        self.info_lb.setWordWrap(True)
        lay.addWidget(self.info_lb)

        cfg = updater.load_update_config()

        lay.addWidget(QLabel("<b>本地游戏 Pak 地址（支持游戏根目录 / Paks 目录 / .apk）</b>"))
        pak_row = QHBoxLayout()
        self.pak_edit = QLineEdit(cfg.get("paks_path") or "")
        self.pak_edit.setPlaceholderText(r"例如：D:\Games\RocoKingdomWorld\Win64\NRC\Content\Paks")
        self.btn_browse_dir = QPushButton("选目录…")
        self.btn_browse_dir.clicked.connect(self._pick_pak_dir)
        self.btn_browse_apk = QPushButton("选 .apk")
        self.btn_browse_apk.clicked.connect(self._pick_apk)
        pak_row.addWidget(self.pak_edit, 1)
        pak_row.addWidget(self.btn_browse_dir)
        pak_row.addWidget(self.btn_browse_apk)
        lay.addLayout(pak_row)

        opt_row = QHBoxLayout()
        self.chk_force = QCheckBox("强制重新解包")
        self.chk_force.setToolTip("忽略本地增量缓存，从头提取数据表与协议文件")
        opt_row.addWidget(self.chk_force)
        opt_row.addStretch(1)
        lay.addLayout(opt_row)

        act_row = QHBoxLayout()
        self.btn_one_click = QPushButton("一键更新全部数据")
        self.btn_one_click.setStyleSheet(
            "QPushButton{background:#2d6cdf;border:1px solid #4c8dff;font-weight:bold;padding:6px 14px;}"
            "QPushButton:hover{background:#3a7bf2;}"
            "QPushButton:disabled{background:#2a3448;color:#7e8799;border-color:#3a455a;}"
        )
        self.btn_one_click.clicked.connect(self._start_one_click)
        self.btn_cancel = QPushButton("取消")
        self.btn_cancel.setVisible(False)
        self.btn_cancel.clicked.connect(self._cancel_running)
        act_row.addWidget(self.btn_one_click, 1)
        act_row.addWidget(self.btn_cancel)
        lay.addLayout(act_row)

        self.prog = QProgressBar()
        self.prog.setVisible(False)
        lay.addWidget(self.prog)

        self.msg_lb = QLabel("")
        self.msg_lb.setWordWrap(True)
        self.msg_lb.setStyleSheet("color:#9aa3b8;")
        lay.addWidget(self.msg_lb)

        # 高级选项（默认折叠，保持主界面极简）
        self.btn_adv = QPushButton("▶ 高级选项 / AES 密钥 / 离线导入")
        self.btn_adv.setStyleSheet("QPushButton{text-align:left;background:transparent;border:none;color:#8fb3ff;padding:2px;}")
        self.btn_adv.clicked.connect(self._toggle_advanced)
        lay.addWidget(self.btn_adv)

        self.adv_box = QWidget()
        self.adv_box.setVisible(False)
        adv_lay = QVBoxLayout(self.adv_box)
        adv_lay.setContentsMargins(6, 4, 6, 4)
        adv_lay.setSpacing(6)

        self.aes_edit = QLineEdit(cfg.get("aes_key") or "")
        self.aes_edit.setPlaceholderText("自定义 AES 密钥（留空使用内置当前版本密钥）")
        adv_lay.addWidget(QLabel("Pak AES 密钥（版本换钥时填写）"))
        adv_lay.addWidget(self.aes_edit)

        row_loc = QHBoxLayout()
        b_auth = QPushButton("导入已解包目录…")
        b_auth.clicked.connect(self._import_auth)
        row_loc.addWidget(b_auth)
        row_loc.addStretch(1)
        adv_lay.addLayout(row_loc)
        lay.addWidget(self.adv_box)

        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

        self.sig_prog.connect(self._on_prog)
        self.sig_status.connect(self._on_status)
        self.sig_done.connect(self._on_done)
        self._refresh_info()
        self.adjustSize()

    def _toggle_advanced(self):
        vis = not self.adv_box.isVisible()
        self.adv_box.setVisible(vis)
        self.btn_adv.setText(("▼" if vis else "▶") + " 高级选项 / AES 密钥 / 离线导入")
        self.adjustSize()

    def _refresh_info(self):
        s = updater.db_summary(self.db.path)
        d_ts = s["meta"].get("paks_updated_at") or s["meta"].get("data_updated_at") or "初始内置"
        exe_ok = paths.unpacker_exe().is_file()
        engine = "<span style='color:#4cd964'>就绪</span>" if exe_ok else "<span style='color:#ff7a7a'>缺失 tools/NrcUnpack.exe</span>"
        self.info_lb.setText(
            f"当前本地库：精灵 <b>{s['pets']}</b> · 技能 <b>{s['skills']}</b> · Buff <b>{s['buffs']}</b><br>"
            f"<span style='color:#9aa3b8'>基础表：{d_ts} ｜ 解包引擎：{engine}</span>"
        )

    def _save_form_config(self) -> dict:
        cfg = {
            "paks_path": self.pak_edit.text().strip(),
            "aes_key": self.aes_edit.text().strip(),
        }
        updater.save_update_config(cfg)
        return cfg

    def _set_busy(self, busy: bool):
        self._running = busy
        for w in (self.btn_one_click, self.btn_browse_dir, self.btn_browse_apk, self.pak_edit):
            w.setEnabled(not busy)
        self.btn_cancel.setVisible(busy)
        self.prog.setVisible(busy)
        if busy:
            self.prog.setRange(0, 0)

    def _cancel_running(self):
        self._cancel = True
        self.msg_lb.setText("正在取消…")

    def _pick_pak_dir(self):
        start = self.pak_edit.text().strip() or ""
        d = QFileDialog.getExistingDirectory(self, "选择本地游戏安装目录或 Paks 目录", start)
        if d:
            self.pak_edit.setText(d)

    def _pick_apk(self):
        start = self.pak_edit.text().strip() or ""
        path, _ = QFileDialog.getOpenFileName(self, "选择游戏 .apk 安装包", start, "Android APK (*.apk)")
        if path:
            self.pak_edit.setText(path)

    def _finish_reload(self, text: str):
        self.db.reload()
        self._refresh_info()
        self.msg_lb.setText(text)
        if self.on_updated:
            self.on_updated()

    def _import_auth(self):
        d = QFileDialog.getExistingDirectory(self, "选择已解包目录（Bin 目录或 petbase.json 目录）")
        if not d:
            return
        try:
            r = updater.import_authority_dir(d, self.db.path)
            extra = f" ｜ 协议库 {r['rkpp_entities']} 条" if "rkpp_entities" in r else ""
            self._finish_reload(f"导入成功：精灵 {r['pets']} / 技能 {r['skills']} / Buff {r['buffs']}{extra}")
        except Exception as e:
            self.msg_lb.setText(f"导入失败：{e}")

    def _start_one_click(self):
        cfg = self._save_form_config()
        if not cfg["paks_path"]:
            self.msg_lb.setText("请先填写本地游戏 Paks 目录")
            return
        self._cancel = False
        self._set_busy(True)
        self.msg_lb.setText("正在启动一键更新…")
        force_unpack = self.chk_force.isChecked()

        def run():
            res = updater.one_click_update(
                paks_path=cfg["paks_path"],
                aes_key=cfg["aes_key"],
                force_unpack=force_unpack,
                db_path=self.db.path,
                on_progress=lambda i, t: self.sig_prog.emit(i, t),
                on_status=lambda s: self.sig_status.emit(s),
                cancel_check=lambda: self._cancel,
            )
            self.sig_done.emit(res)

        threading.Thread(target=run, daemon=True, name="roco_one_click_update").start()

    def _on_prog(self, i: int, total: int):
        if total > 0:
            self.prog.setRange(0, total)
            self.prog.setValue(i)

    def _on_status(self, text: str):
        self.msg_lb.setText(text)

    def _on_done(self, res: dict):
        self._set_busy(False)
        if not res.get("ok"):
            self.msg_lb.setText(f"<span style='color:#ff9a9a'>更新失败：{res.get('error', '未知错误')}</span>")
            return
        parts = []
        if res.get("pak"):
            p = res["pak"]
            parts.append(
                f"Pak 同步成功（挂载 {p['mounted_vfs']} 包）：精灵 {p['pets']} / 技能 {p['skills']} / Buff {p['buffs']}"
                + (f" / 协议实体 {p['rkpp_entities']}" if p.get("rkpp_entities") else "")
            )
        if res.get("warnings"):
            parts.append("<span style='color:#ffc34d'>" + "；".join(res["warnings"]) + "</span>")
        self._finish_reload("<br>".join(parts) if parts else "更新完成")

    def closeEvent(self, e):
        self._cancel = True
        super().closeEvent(e)


class HudWindow(QWidget):
    sig_event = pyqtSignal(dict)
    sig_status = pyqtSignal(str)

    W = 372
    EDGE = 8
    _CURSORS = {
        "lt": Qt.SizeFDiagCursor, "rb": Qt.SizeFDiagCursor,
        "rt": Qt.SizeBDiagCursor, "lb": Qt.SizeBDiagCursor,
        "l": Qt.SizeHorCursor, "r": Qt.SizeHorCursor,
        "t": Qt.SizeVerCursor, "b": Qt.SizeVerCursor,
    }

    def __init__(self, db: RocoDatabase, tracker: BattleTracker):
        super().__init__()
        self.db, self.tracker = db, tracker
        self.collapsed = False
        self.click_through = False
        self._drag = None
        self._resize_edge = ""
        self._resize_origin = None
        self._resize_geo = None
        self._user_resized = False
        self._expanded_h = 0
        self.font_px = 12
        self.demo: DemoBattle | None = None
        self.demo_timer = QTimer(self)
        self.demo_timer.timeout.connect(self.demo_step)
        self.capture = CaptureService(lambda ev: self.sig_event.emit(ev), lambda s: self.sig_status.emit(s))
        self.sig_event.connect(self.on_event)
        self.sig_status.connect(self.set_status)
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_Hover, True)
        self.setMouseTracking(True)
        self.setStyleSheet(styles.QSS)
        self.setMinimumSize(300, 38)
        self.resize(self.W, 420)
        self._build()
        self._build_tray()
        self.refresh()

    # ------------------------------------------------------------ UI 构建
    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(5)
        # 顶栏
        top = QHBoxLayout()
        self.dot = QLabel("●")
        self.dot.setStyleSheet("color:#8a909c;")
        self.title = QLabel("<b>RocoTactics</b>")
        self.round_lb = QLabel("")
        self.status_lb = QLabel("待机")
        self.status_lb.setStyleSheet("color:#9aa3b8;font-size:11px;")
        top.addWidget(self.dot)
        top.addWidget(self.title)
        top.addWidget(self.round_lb)
        top.addStretch(1)
        top.addWidget(self.status_lb)
        self.btn_menu = QToolButton()
        self.btn_menu.setText("≡")
        self.btn_menu.setPopupMode(QToolButton.InstantPopup)
        self.btn_menu.setMenu(self._build_menu())
        self.btn_fold = QToolButton()
        self.btn_fold.setText("▁")
        self.btn_fold.clicked.connect(self.toggle_collapse)
        btn_close = QToolButton()
        btn_close.setText("✕")
        btn_close.clicked.connect(QApplication.quit)
        for b in (self.btn_menu, self.btn_fold, btn_close):
            top.addWidget(b)
        root.addLayout(top)

        self.body = QWidget()
        bl = QVBoxLayout(self.body)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(5)
        root.addWidget(self.body)

        # 对手
        self.en_head = QLabel("等待对局…")
        self.en_hp = HpBar()
        self.en_buffs = QLabel("")
        self.en_buffs.setWordWrap(True)
        self.en_buffs.setToolTip("琥珀色[印]=场地印记(换宠留场)｜紫色=随宠持久(如冻结，离场保留)｜灰蓝=临时(离场清除)")
        self.en_eor = QLabel("")
        self.en_eor.setStyleSheet("color:#c7cfe0;font-size:11px;")
        self.en_eor.setWordWrap(True)
        self.en_eor.hide()
        self.en_speed = QLabel("")
        self.en_speed.setWordWrap(True)
        self.en_stats = QLabel("")
        self.en_stats.setWordWrap(True)
        self.en_slots = [Chip() for _ in range(4)]
        slot_l = QHBoxLayout()
        slot_l.setSpacing(3)
        for c in self.en_slots:
            slot_l.addWidget(c)
        self.en_roster = RosterStrip()
        self.en_roster.clicked.connect(lambda i: self._set_active("enemy", i))
        self.en_notes = QLabel("")
        self.en_notes.setStyleSheet("color:#8fb3ff;font-size:11px;")
        self.en_notes.setWordWrap(True)
        for w in (self.en_head, self.en_hp, self.en_buffs, self.en_eor, self.en_speed, self.en_stats):
            bl.addWidget(w)
        bl.addLayout(slot_l)
        bl.addWidget(self.en_notes)
        bl.addWidget(self.en_roster)

        sep = QLabel()
        sep.setFixedHeight(1)
        sep.setStyleSheet("background:rgba(255,255,255,30);")
        bl.addWidget(sep)

        # 我方
        self.my_head = QLabel("")
        self.my_hp = HpBar()
        self.my_buffs = QLabel("")
        self.my_buffs.setWordWrap(True)
        self.my_buffs.setToolTip("琥珀色[印]=场地印记(换宠留场)｜紫色=随宠持久(如冻结，离场保留)｜灰蓝=临时(离场清除)")
        self.my_eor = QLabel("")
        self.my_eor.setStyleSheet("color:#c7cfe0;font-size:11px;")
        self.my_eor.setWordWrap(True)
        self.my_eor.hide()
        bl.addWidget(self.my_head)
        bl.addWidget(self.my_hp)
        bl.addWidget(self.my_buffs)
        bl.addWidget(self.my_eor)
        self.rows = [DamageRow() for _ in range(4)]
        for r in self.rows:
            bl.addWidget(r)
        self.threat_lb = QLabel("")
        self.threat_lb.setWordWrap(True)
        bl.addWidget(self.threat_lb)
        self.my_roster = RosterStrip()
        self.my_roster.clicked.connect(lambda i: self._set_active("my", i))
        bl.addWidget(self.my_roster)
        self.last_lb = QLabel("")
        self.last_lb.setStyleSheet("color:#9aa3b8;font-size:11px;")
        self.last_lb.setWordWrap(True)
        bl.addWidget(self.last_lb)

    def _build_menu(self) -> QMenu:
        m = QMenu(self)
        m.addAction("启动实时抓包", self.start_live)
        self.iface_menu = m.addMenu("选择网卡抓包")
        self.iface_menu.aboutToShow.connect(self._fill_ifaces)
        m.addAction("加载 pcap 回放…", self.load_pcap)
        m.addAction("停止抓包", self.stop_capture)
        m.addSeparator()
        m.addAction("演示：自动播放", self.demo_auto)
        m.addAction("演示：下一步", self.demo_step)
        m.addSeparator()
        m.addAction("手动设置我方精灵…", lambda: self.pick_pet("my"))
        m.addAction("手动设置对手精灵…", lambda: self.pick_pet("enemy"))
        m.addAction("设置对手性格…", self.pick_nature)
        m.addAction("清空当前 Buff", lambda: (self.tracker.clear_buffs(), self.refresh()))
        m.addAction("重置本局", self.reset_battle)
        m.addAction("更新数据…", self.open_updater)
        m.addSeparator()
        sl = QSlider(Qt.Horizontal)
        sl.setRange(40, 100)
        sl.setValue(100)
        sl.valueChanged.connect(lambda v: self.setWindowOpacity(v / 100))
        wa = QWidgetAction(m)
        holder = QWidget()
        hl = QHBoxLayout(holder)
        hl.setContentsMargins(8, 2, 8, 2)
        hl.addWidget(QLabel("透明度"))
        hl.addWidget(sl)
        wa.setDefaultWidget(holder)
        m.addAction(wa)

        fsl = QSlider(Qt.Horizontal)
        fsl.setRange(10, 20)
        fsl.setValue(self.font_px)
        flb = QLabel(f"{self.font_px}px")
        flb.setFixedWidth(32)
        fsl.valueChanged.connect(lambda v: (flb.setText(f"{v}px"), self.set_font_size(v)))
        fwa = QWidgetAction(m)
        fholder = QWidget()
        fhl = QHBoxLayout(fholder)
        fhl.setContentsMargins(8, 2, 8, 2)
        fhl.addWidget(QLabel("字体"))
        fhl.addWidget(fsl)
        fhl.addWidget(flb)
        fwa.setDefaultWidget(fholder)
        m.addAction(fwa)
        m.addAction("点击穿透 (F9)", self.toggle_click_through)
        m.addAction("显示/隐藏 (F8)", self.toggle_visible)
        m.addSeparator()
        m.addAction("退出", QApplication.quit)
        return m

    def _build_tray(self):
        pm = QPixmap(32, 32)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        p.setBrush(QColor("#4c8dff"))
        p.setPen(Qt.NoPen)
        p.drawEllipse(2, 2, 28, 28)
        p.setPen(QColor("white"))
        p.drawText(pm.rect(), Qt.AlignCenter, "R")
        p.end()
        self.tray = QSystemTrayIcon(QIcon(pm), self)
        tm = QMenu()
        tm.addAction("显示/隐藏", self.toggle_visible)
        tm.addAction("点击穿透开/关", self.toggle_click_through)
        tm.addAction("退出", QApplication.quit)
        self.tray.setContextMenu(tm)
        self.tray.activated.connect(lambda r: self.toggle_visible() if r == QSystemTrayIcon.Trigger else None)
        self.tray.show()

    # ------------------------------------------------------------ 窗口行为
    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setBrush(QColor(*styles.BG))
        p.setPen(QColor(255, 255, 255, 40))
        p.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), 10, 10)

    def _edge_at(self, pos: QPoint) -> str:
        m = self.EDGE
        e = ""
        if pos.x() <= m:
            e += "l"
        elif pos.x() >= self.width() - m:
            e += "r"
        if not self.collapsed:
            if pos.y() <= m:
                e += "t"
            elif pos.y() >= self.height() - m:
                e += "b"
        return e

    def _update_cursor(self, pos: QPoint):
        e = self._edge_at(pos)
        self.setCursor(self._CURSORS.get(e, Qt.ArrowCursor))

    def event(self, e):
        if e.type() == QEvent.HoverMove and not self._resize_edge and self._drag is None:
            self._update_cursor(e.pos())
        return super().event(e)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            edge = self._edge_at(e.pos())
            if edge:
                self._resize_edge = edge
                self._resize_origin = e.globalPos()
                self._resize_geo = QRect(self.geometry())
                self._drag = None
            else:
                self._resize_edge = ""
                self._drag = e.globalPos() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, e):
        if self._resize_edge and e.buttons() & Qt.LeftButton:
            d = e.globalPos() - self._resize_origin
            g = QRect(self._resize_geo)
            min_w = self.minimumWidth()
            min_h = self.sizeHint().height() if self.collapsed else max(180, self.minimumHeight())
            if "l" in self._resize_edge:
                g.setLeft(min(g.left() + d.x(), g.right() - min_w + 1))
            if "r" in self._resize_edge:
                g.setRight(max(g.right() + d.x(), g.left() + min_w - 1))
            if "t" in self._resize_edge:
                g.setTop(min(g.top() + d.y(), g.bottom() - min_h + 1))
            if "b" in self._resize_edge:
                g.setBottom(max(g.bottom() + d.y(), g.top() + min_h - 1))
            self.setGeometry(g)
            self._user_resized = True
        elif self._drag is not None and e.buttons() & Qt.LeftButton:
            self.move(e.globalPos() - self._drag)
        else:
            self._update_cursor(e.pos())

    def mouseReleaseEvent(self, _):
        self._drag = None
        self._resize_edge = ""
        self._resize_geo = None

    def toggle_collapse(self):
        if not self.collapsed:
            self._expanded_h = self.height()
        self.collapsed = not self.collapsed
        self.body.setVisible(not self.collapsed)
        self.btn_fold.setText("▔" if self.collapsed else "▁")
        target_h = (self.sizeHint().height() if self.collapsed
                    else max(self._expanded_h or 0, self.sizeHint().height()))
        QTimer.singleShot(0, lambda: self.resize(self.width(), target_h))

    def toggle_visible(self):
        self.setVisible(not self.isVisible())

    def toggle_click_through(self):
        self.click_through = not self.click_through
        pos = self.pos()
        self.setWindowFlag(Qt.WindowTransparentForInput, self.click_through)
        self.show()
        self.move(pos)
        self.set_status("点击穿透开启（F9 恢复）" if self.click_through else "点击穿透关闭")

    def set_font_size(self, px: int):
        self.font_px = max(9, min(24, int(px)))
        sub = max(9, self.font_px - 1)
        self.setStyleSheet(styles.build_qss(self.font_px))
        self.status_lb.setStyleSheet(f"color:#9aa3b8;font-size:{sub}px;")
        self.en_eor.setStyleSheet(f"color:#c7cfe0;font-size:{sub}px;")
        self.my_eor.setStyleSheet(f"color:#c7cfe0;font-size:{sub}px;")
        self.en_notes.setStyleSheet(f"color:#8fb3ff;font-size:{sub}px;")
        self.last_lb.setStyleSheet(f"color:#9aa3b8;font-size:{sub}px;")
        self.en_hp.set_font_px(self.font_px)
        self.my_hp.set_font_px(self.font_px)
        self.en_roster.set_font_px(self.font_px)
        self.my_roster.set_font_px(self.font_px)
        for c in self.en_slots:
            c.set_font_px(self.font_px)
        self.refresh()

    def _set_active(self, side: str, idx: int):
        self.tracker.set_active(side, idx)
        self.refresh()

    def closeEvent(self, e):
        self.demo_timer.stop()
        try:
            self.capture.stop()
        except Exception:
            pass
        self.tray.hide()
        if getattr(self, "_hk_filter", None) is not None:
            for i in (1, 2):
                ctypes.windll.user32.UnregisterHotKey(None, i)
        super().closeEvent(e)

    def register_hotkeys(self, app: QApplication):
        if sys.platform != "win32" or app.platformName() == "offscreen":
            return
        self._hk_filter = _HotkeyFilter(lambda i: self.toggle_visible() if i == 1 else self.toggle_click_through())
        app.installNativeEventFilter(self._hk_filter)
        for i, vk in ((1, VK_F8), (2, VK_F9)):
            ctypes.windll.user32.RegisterHotKey(None, i, 0, vk)

    # ------------------------------------------------------------ 动作
    def set_status(self, text: str):
        self.status_lb.setText(text)
        self.dot.setStyleSheet("color:#4cd964;" if ("监听" in text or "密钥" in text or "回放" in text) else "color:#ffc34d;" if "失败" in text else "color:#8a909c;")

    def on_event(self, ev: dict):
        self.tracker.on_event(ev)
        self.refresh()

    def start_live(self, iface=None):
        self.capture.start_live(iface)

    def stop_capture(self):
        self.capture.stop()
        self.set_status("已停止抓包")

    def _fill_ifaces(self):
        self.iface_menu.clear()
        try:
            for name, desc in self.capture.list_interfaces():
                self.iface_menu.addAction(f"{name}  {desc}"[:60], lambda n=name: self.start_live(n))
        except Exception as exc:
            self.iface_menu.addAction(f"枚举失败: {exc}"[:60])

    def load_pcap(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择 pcap", "", "pcap (*.pcap *.pcapng)")
        if path:
            self.capture.start_pcap(path)

    def open_updater(self):
        UpdateDialog(self.db, self.refresh, self).exec_()

    def reset_battle(self):
        self.demo_timer.stop()
        self.tracker.reset()
        self.capture.converter.reset_battle()
        self.refresh()

    def _ensure_demo(self):
        if self.demo is None or not self.demo.has_next():
            self.demo = DemoBattle(self.db)
            self.tracker.reset()

    def demo_step(self):
        self._ensure_demo()
        for ev in self.demo.next_step():
            self.tracker.on_event(ev)
        if not self.demo.has_next():
            self.demo_timer.stop()
        self.set_status("演示回放")
        self.refresh()

    def demo_auto(self):
        self.demo = None
        self._ensure_demo()
        self.demo_timer.start(1400)

    def pick_pet(self, side: str):
        dlg = PetPicker(self.db, "设置" + ("我方" if side == "my" else "对手") + "精灵", self)
        if dlg.exec_() == QDialog.Accepted:
            pet, slot = dlg.result_pet()
            if pet:
                self.tracker.set_pet(side, slot, pet)
                self.tracker.set_active(side, slot)
                self.refresh()

    def pick_nature(self):
        names = [n["name"] for n in NATURES.values()]
        name, ok = QInputDialog.getItem(self, "对手性格", "性格：", names, 0, False)
        if ok:
            nid = next(k for k, v in NATURES.items() if v["name"] == name)
            idx = self.tracker.active["enemy"]
            if idx is not None:
                self.tracker.set_nature("enemy", idx, nid)
                self.refresh()

    @staticmethod
    def _buffs_html(buffs: list[dict]) -> str:
        parts = []
        for b in buffs:
            name = (b.get("name") or "").strip()
            if not name:
                continue
            cnt = "" if b["n"] <= 1 else f'×{b["n"]}'
            sc = b.get("scope", "temp")
            if sc == "area":
                parts.append(f'<span style="background:#4b3d1e;color:#ffd479;border-radius:3px;padding:0 4px">印·{name}{cnt}</span>')
            elif sc == "persist":
                parts.append(f'<span style="background:#3e315c;color:#d2c4ff;border-radius:3px;padding:0 4px">{name}{cnt}</span>')
            else:
                parts.append(f'<span style="background:#3a4a6a;border-radius:3px;padding:0 4px">{name}{cnt}</span>')
        return " ".join(parts)

    @staticmethod
    def _eor_html(eor: dict | None) -> str:
        if not eor:
            return ""
        segs: list[str] = []
        if eor.get("blocked"):
            segs.append(f'<span style="color:#9aa3b8">回合末：{eor.get("reason") or "屏蔽"}</span>')
        elif eor.get("items"):
            parts = []
            for it in eor["items"]:
                d = int(it["delta"])
                stk = f'×{it["stacks"]}' if (it.get("stacks") or 1) > 1 else ""
                m = f'({it["mult"]}次)' if (it.get("mult") or 1) > 1 else ""
                col = "#ff9a9a" if d < 0 else "#4cd964"
                sign = "+" if d > 0 else ""
                parts.append(f'<span style="color:{col}">{it["label"]}{stk}{m} {sign}{d}</span>')
            net = int(eor.get("net") or 0)
            hdr_col = "#ff9a9a" if net < 0 else "#4cd964" if net > 0 else "#9aa3b8"
            if eor.get("lethal"):
                tail = ' → <b style="color:#ff5a5a">回合末倒下</b>'
            else:
                tail = f' → <b>剩 {eor["hp_after"]}</b>'
            segs.append(f'<span style="color:{hdr_col}">回合末</span> ' + " · ".join(parts) + tail)
        el = eor.get("electric")
        if el:
            segs.append(f'<span style="color:#ffd479">⚡引电{el["stacks"]}/2(满层-{el["burst"]})</span>')
        return " ｜ ".join(segs)

    # ------------------------------------------------------------ 渲染
    def refresh(self):
        s = self.tracker.snapshot()
        w_tag = f' · <span style="color:#6fd3ff">{s["weather"]}</span>' if s.get("weather") else ""
        self.round_lb.setText(f'<span style="color:#9aa3b8">第{s["round"]}回合 · {s["phase"]}</span>{w_tag}' if s["round"] else "")
        en, my = s["enemy"], s["my"]
        head_px = self.font_px + 2
        sub_px = max(9, self.font_px - 1)
        if en:
            en_lv = f' <span style="background:#1f3d4f;color:#6fd3ff;border-radius:3px;padding:0 4px;font-size:{sub_px}px;">Lv.{en["level"]}</span>' if en.get("level") and en["level"] != 60 else ""
            tr_tag = f' <span style="background:#2d3b55;color:#a9d1ff;border-radius:3px;padding:0 4px;font-size:{sub_px}px;">{en["trait_name"]}</span>' if en.get("trait_name") else ""
            nat_txt = en.get("nature_tag") or en.get("hp_hint") or ""
            self.en_head.setText(f'<b style="font-size:{head_px}px">敌 {en["name"]}</b>{en_lv} {type_html(en["types"])}{tr_tag}'
                                 + (f' <span style="color:#9aa3b8">{nat_txt}</span>' if nat_txt else "")
                                 + ("  <span style='color:#ff9a9a'>弱点 " + " ".join(f"{e}×{m:g}" for e, m in en.get("weak", [])[:3]) + "</span>" if en.get("weak") else ""))
            tips = []
            if en.get("trait_name"):
                tips.append(f'{en["trait_name"]}：{en["trait_desc"]}')
            if en.get("nature_tip"):
                tips.append(en["nature_tip"])
            self.en_head.setToolTip("\n".join(tips))
            self.en_hp.set_values(en["hp"], en["max_hp"], en["energy"], en["alive"], en.get("shield", 0))
            en_b = self._buffs_html(en["buffs"])
            self.en_buffs.setText(en_b)
            self.en_buffs.setVisible(bool(en_b))
            en_e = self._eor_html(s.get("enemy_eor"))
            self.en_eor.setText(en_e)
            self.en_eor.setVisible(bool(en_e))
        else:
            self.en_head.setText("等待对局…（菜单可手动设置/演示/抓包）")
            self.en_hp.set_values(0, 0)
            self.en_buffs.setText("")
            self.en_buffs.hide()
            self.en_eor.setText("")
            self.en_eor.hide()
        sp = s["speed"]
        self.en_speed.setText(
            f'<b>速度</b> 我 {sp["my"][0]}{"" if sp["my"][0] == sp["my"][1] else "-" + str(sp["my"][1])} vs 敌 {sp["enemy"][0]}-{sp["enemy"][1]}  '
            f'<b style="color:{"#4cd964" if sp["verdict"] == "我方先手" else "#ff7a7a" if sp["verdict"] == "敌方先手" else "#ffc34d"}">{sp["verdict"]}</b>' if sp else "")
        self.en_stats.setText(" ".join(f'{STAT_LABEL[k]}<b>{lo}{"" if lo == hi else "-" + str(hi)}</b>' for k, (lo, hi) in s["enemy_stats"].items()
                                       if k != "speed") if s["enemy_stats"] else "")
        self.en_stats.setStyleSheet(f"color:#c7cfe0;font-size:{sub_px}px;")
        for i, c in enumerate(self.en_slots):
            sl = s["enemy_slots"][i] if i < len(s["enemy_slots"]) else None
            c.show_skill(sl["name"], sl["element"], True, sl.get("preview")) if sl else c.show_empty()
        notes_txt = "；".join(en["notes"][-2:]) if en and en["notes"] else ""
        self.en_notes.setText(notes_txt)
        self.en_notes.setVisible(bool(notes_txt))
        self.en_roster.set_team([p for p in s["enemy_team"] if p])

        if my:
            my_lv = f' <span style="background:#1f3d4f;color:#6fd3ff;border-radius:3px;padding:0 4px;font-size:{sub_px}px;">Lv.{my["level"]}</span>' if my.get("level") and my["level"] != 60 else ""
            my_tr = f' <span style="background:#2d3b55;color:#a9d1ff;border-radius:3px;padding:0 4px;font-size:{sub_px}px;">{my["trait_name"]}</span>' if my.get("trait_name") else ""
            self.my_head.setText(f'<b style="font-size:{head_px}px">我 {my["name"]}</b>{my_lv} {type_html(my["types"])}{my_tr}')
            self.my_head.setToolTip(f'{my["trait_name"]}：{my["trait_desc"]}' if my.get("trait_name") else "")
            self.my_hp.set_values(my["hp"], my["max_hp"], my["energy"], my["alive"], my.get("shield", 0))
            my_b = self._buffs_html(my["buffs"])
            self.my_buffs.setText(my_b)
            self.my_buffs.setVisible(bool(my_b))
            my_e = self._eor_html(s.get("my_eor"))
            self.my_eor.setText(my_e)
            self.my_eor.setVisible(bool(my_e))
        else:
            self.my_head.setText("我方精灵未识别")
            self.my_hp.set_values(0, 0)
            self.my_buffs.setText("")
            self.my_buffs.hide()
            self.my_eor.setText("")
            self.my_eor.hide()
        for i, r in enumerate(self.rows):
            r.set_preview(s["my_skills"][i] if i < len(s["my_skills"]) else None)
        if s["threats"]:
            parts = []
            for t in s["threats"]:
                ctr = t.get("counter")
                if t.get("min") is not None:
                    ex = t.get("extra")
                    lo, hi = (ex["total_min"], ex["total_max"]) if ex else (t["min"], t["max"])
                    star = '<span style="color:#d2a8ff">✦</span>' if ex else ""
                    rng = (str(lo) if lo == hi else f"{lo}-{hi}") + star
                    ko_s = t.get("eor_ko") or (ex["total_ko"] if ex else t["ko"])
                    if ctr and ctr.get("min") is not None:
                        c_ex = ctr.get("extra")
                        clo, chi = (c_ex["total_min"], c_ex["total_max"]) if c_ex else (ctr["min"], ctr["max"])
                        c_star = '<span style="color:#d2a8ff">✦</span>' if c_ex else ""
                        c_rng = (str(clo) if clo == chi else f"{clo}-{chi}") + c_star
                        c_ko_s = ctr.get("eor_ko") or (c_ex["total_ko"] if c_ex else ctr["ko"])
                        parts.append(f'{t["name"]} {rng}/<span style="color:#ffd479">应</span>{c_rng}({c_ko_s})')
                    else:
                        parts.append(f'{t["name"]} {rng}({ko_s})')
                elif ctr and ctr.get("min") is not None:
                    c_ex = ctr.get("extra")
                    clo, chi = (c_ex["total_min"], c_ex["total_max"]) if c_ex else (ctr["min"], ctr["max"])
                    c_star = '<span style="color:#d2a8ff">✦</span>' if c_ex else ""
                    c_rng = (str(clo) if clo == chi else f"{clo}-{chi}") + c_star
                    c_ko_s = ctr.get("eor_ko") or (c_ex["total_ko"] if c_ex else ctr["ko"])
                    parts.append(f'{t["name"]} <span style="color:#ffd479">应</span>{c_rng}({c_ko_s})')
            self.threat_lb.setText("<span style='color:#ff9a9a'>⚠ 对方威胁</span> " + "；".join(parts))
            self.threat_lb.show()
        else:
            self.threat_lb.setText("")
            self.threat_lb.hide()
        self.my_roster.set_team([p for p in s["my_team"] if p])
        self.last_lb.setText(s["last"])
        if not self.collapsed:
            if self.body.layout():
                self.body.layout().activate()
            if self.layout():
                self.layout().activate()
            hfw = self.layout().heightForWidth(self.width()) if self.layout() and self.layout().hasHeightForWidth() else 0
            need_h = max(self.sizeHint().height(), hfw)
            if not self._user_resized or need_h > self.height():
                self.resize(self.width(), need_h)
