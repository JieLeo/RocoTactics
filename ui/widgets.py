"""自绘/复合小控件。"""
from __future__ import annotations

from PyQt5.QtCore import QRectF, Qt, pyqtSignal
from PyQt5.QtGui import QColor, QFont, QPainter, QPen
from PyQt5.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QWidget

from core.constants import ELEMENT_COLOR
from .styles import KO_COLOR


def type_html(types) -> str:
    return " ".join(
        f'<span style="background:{ELEMENT_COLOR.get(t, "#777")};color:#10141e;border-radius:3px;padding:0 4px;">{t}</span>'
        for t in types)


class HpBar(QWidget):
    """血条 + 文本 + 能量点。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.cur = self.mx = self.shield = 0
        self.energy = None
        self.alive = True
        self.font_px = 12
        self.setFixedHeight(18)

    def set_font_px(self, px: int):
        self.font_px = px
        self.setFixedHeight(max(16, px + 6))
        self.update()

    def set_values(self, cur, mx, energy=None, alive=True, shield=0):
        self.cur, self.mx, self.energy, self.alive, self.shield = cur or 0, mx or 0, energy, alive, max(0, int(shield or 0))
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        bar_w = w - (70 if self.energy is not None else 0)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 28))
        p.drawRoundedRect(QRectF(0, 1, bar_w, h - 2), 4, 4)
        frac = (self.cur / self.mx) if self.mx else 0
        col = QColor("#4cd964") if frac > .5 else QColor("#ffc34d") if frac > .2 else QColor("#ff5a5a")
        if not self.alive:
            col = QColor("#666a73")
        p.setBrush(col)
        p.drawRoundedRect(QRectF(0, 1, max(0.0, bar_w * frac), h - 2), 4, 4)
        if self.shield > 0 and self.mx:
            sh_frac = min(1.0, self.shield / self.mx)
            p.setBrush(QColor(111, 211, 255, 110))
            p.drawRoundedRect(QRectF(0, 1, max(0.0, bar_w * sh_frac), 4), 2, 2)
        p.setPen(QColor("#ffffff"))
        f = QFont(self.font())
        f.setPixelSize(max(9, self.font_px - 1))
        f.setBold(True)
        p.setFont(f)
        sh_txt = f" +{self.shield}盾" if self.shield > 0 else ""
        txt = f"{self.cur}/{self.mx}{sh_txt}  {round(frac * 100)}%" if self.mx else "—"
        p.drawText(QRectF(0, 0, bar_w, h), Qt.AlignCenter, txt)
        if self.energy is not None:
            p.setPen(QPen(QColor("#6fd3ff")))
            p.drawText(QRectF(bar_w + 4, 0, 66, h), Qt.AlignVCenter | Qt.AlignLeft, f"⚡{self.energy}")


class Chip(QLabel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAlignment(Qt.AlignCenter)
        self.font_px = 12

    def set_font_px(self, px: int):
        self.font_px = px

    def show_skill(self, name: str, element: str, revealed: bool, pct=None, preview: dict | None = None):
        col = ELEMENT_COLOR.get(element, "#8a909c")
        sub_px = max(9, self.font_px - 2)
        title = name if revealed else (f"{name} {pct:.0f}%" if pct is not None else name)
        sub = ""
        tip = f"{'已释放' if revealed else '热门猜测'}：{name}" + (f"（{element}）" if element else "")
        if preview:
            if preview.get("min") is not None:
                rng = str(preview["min"]) if preview["min"] == preview["max"] else f'{preview["min"]}-{preview["max"]}'
                ko = preview.get("ko") or ""
                kc = KO_COLOR.get(ko, "#d6dce8")
                eff = preview.get("eff", 1.0)
                eff_s = f"×{eff:g} " if eff != 1.0 else ""
                sub = f'<br><span style="font-size:{sub_px}px;color:{kc};font-weight:normal;">{eff_s}{rng}</span>'
                pmin, pmax = preview.get("pct_min"), preview.get("pct_max")
                pct_s = (f" ({pmin:g}%)" if pmin == pmax else f" ({pmin:g}-{pmax:g}%)") if pmin is not None else ""
                traits = preview.get("traits") or []
                t_s = f" [{'·'.join(traits)}]" if traits else ""
                tip += f"\n对我方预计伤害：{eff_s}{rng}{pct_s} {ko}{t_s}"
            elif preview.get("text"):
                sub = f'<br><span style="font-size:{sub_px}px;color:#7f8798;font-weight:normal;">变化</span>'
        if revealed:
            c = QColor(col)
            self.setStyleSheet(
                f"background:rgba({c.red()},{c.green()},{c.blue()},70);border:1px solid {col};"
                f"border-radius:4px;padding:2px 4px;font-weight:bold;")
        else:
            self.setStyleSheet("background:transparent;border:1px dashed #5a6378;border-radius:4px;padding:2px 4px;color:#9aa3b8;")
        self.setText(title + sub)
        self.setToolTip(tip)

    def show_empty(self):
        self.setStyleSheet("background:transparent;border:1px dashed #3a4258;border-radius:4px;padding:2px 4px;color:#4a5268;")
        self.setText("—")
        self.setToolTip("")


class DamageRow(QFrame):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("card")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(6, 2, 6, 2)
        lay.setSpacing(6)
        self.bar = QLabel()
        self.bar.setFixedWidth(4)
        self.name = QLabel()
        self.name.setMinimumWidth(84)
        self.eff = QLabel()
        self.eff.setFixedWidth(34)
        self.dmg = QLabel()
        self.dmg.setMinimumWidth(110)
        self.ko = QLabel()
        self.ko.setFixedWidth(60)
        self.ko.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        for wdg in (self.bar, self.name, self.eff, self.dmg, self.ko):
            lay.addWidget(wdg)

    def set_preview(self, pv: dict | None):
        if not pv:
            self.hide()
            return
        self.show()
        col = ELEMENT_COLOR.get(pv.get("element"), "#777")
        self.bar.setStyleSheet(f"background:{col};border-radius:2px;")
        cost = pv.get("cost")
        self.name.setText(f'<b>{pv["name"]}</b>' + (f' <span style="color:#9aa3b8">⚡{cost}</span>' if cost is not None else ""))
        if pv.get("min") is None:
            self.eff.setText("")
            self.dmg.setText(f'<span style="color:#8a909c">{pv.get("text") or "—"}</span>')
            self.ko.setText("")
            return
        eff = pv.get("eff", 1)
        ec = "#ff7a7a" if eff > 1 else "#7aa7ff" if eff < 1 else "#9aa3b8"
        self.eff.setText(f'<span style="color:{ec}">×{eff:g}</span>')
        pct = (f' ({pv["pct_min"]:g}%)' if pv["pct_min"] == pv["pct_max"] else f' ({pv["pct_min"]:g}-{pv["pct_max"]:g}%)') if pv.get("pct_min") is not None else ""
        rng = f'{pv["min"]}' if pv["min"] == pv["max"] else f'{pv["min"]}-{pv["max"]}'
        self.dmg.setText(f"<b>{rng}</b><span style='color:#9aa3b8'>{pct}</span>")
        ko = pv.get("ko", "")
        self.ko.setText(f'<b style="color:{KO_COLOR.get(ko, "#c0c4cc")}">{ko}</b>')
        traits = pv.get("traits") or []
        self.setToolTip(("触发特性：" + "、".join(traits)) if traits else "")


class RosterStrip(QWidget):
    clicked = pyqtSignal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QGridLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setHorizontalSpacing(3)
        lay.setVerticalSpacing(3)
        self.btns = []
        self.font_px = 12
        for i in range(6):
            b = QPushButton()
            b.setFixedHeight(20)
            b.clicked.connect(lambda _=False, i=i: self.clicked.emit(i))
            lay.addWidget(b, i // 3, i % 3)
            self.btns.append(b)

    def set_font_px(self, px: int):
        self.font_px = px
        h = max(18, px + 8)
        for b in self.btns:
            b.setFixedHeight(h)

    def set_team(self, team: list):
        for i, b in enumerate(self.btns):
            pet = team[i] if i < len(team) else None
            if not pet:
                b.hide()
                continue
            b.show()
            frac = (pet["hp"] / pet["max_hp"]) if pet.get("max_hp") else 1
            mark = "✖" if not pet["alive"] else f'{round(frac * 100)}%'
            b.setText(f'{pet["name"]} {mark}')
            want = "active" if pet["active"] else ""
            if b.objectName() != want:
                b.setObjectName(want)
                b.style().unpolish(b)
                b.style().polish(b)
            col = "#666a73" if not pet["alive"] else "#e8ecf3"
            b.setStyleSheet(f"color:{col};font-size:{max(9, self.font_px - 1)}px;padding:0 3px;")
            b.style().unpolish(b)
            b.style().polish(b)
            b.setToolTip(f'{pet["name"]}  {pet["hp"]}/{pet["max_hp"]}（点击设为在场）')
