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


def _fmt_rng(lo: int, hi: int) -> str:
    return str(lo) if lo == hi else f"{lo}-{hi}"


def _fmt_pct(pmin, pmax) -> str:
    if pmin is None:
        return ""
    return f" ({pmin:g}%)" if pmin == pmax else f" ({pmin:g}-{pmax:g}%)"


def _eff_color(eff: float) -> str:
    return "#ff7a7a" if eff > 1 else "#7aa7ff" if eff < 1 else "#9aa3b8"


def _counter_extra_note(ctr: dict) -> str:
    notes = []
    if (ctr.get("hits") or 1) > 1:
        notes.append(f'{ctr["hits"]}连击')
    if ctr.get("ignore_resist"):
        notes.append("无视系别抵抗")
    if ctr.get("note"):
        notes.append(str(ctr["note"]))
    return f"（{'，'.join(notes)}）" if notes else ""


def _extra_inline_html(ex: dict | None) -> str:
    if not ex:
        return ""
    items = ex.get("items") or []
    short = items[0].get("short", "附") if len(items) == 1 else "附"
    rng = _fmt_rng(ex["min"], ex["max"])
    return f' <span style="color:#d2a8ff">+{short}{rng}</span>'


def _display_ko(entry: dict) -> tuple[str, str]:
    """返回 (短展示文本, 颜色键)。"""
    eor_ko = entry.get("eor_ko")
    if eor_ko == "含结算必杀":
        return "结算必杀", "含结算必杀"
    if eor_ko == "含结算可能杀":
        return "结算可杀", "含结算可能杀"
    ex = entry.get("extra")
    if ex and ex.get("total_ko"):
        return ex["total_ko"], ex["total_ko"]
    ko = entry.get("ko", "")
    return ko, ko


def _extra_tip_lines(entry: dict, prefix: str = "") -> list[str]:
    lines: list[str] = []
    ex = entry.get("extra")
    if ex:
        for it in ex.get("items") or []:
            rng = _fmt_rng(it["min"], it["max"])
            stk = f'({it["stacks"]}层)' if it.get("kind") == "starfall" else ""
            eff = it.get("eff")
            eff_s = f"×{eff:g} " if eff is not None else ""
            lines.append(f"{prefix}{it['label']}{stk}：{eff_s}{rng}")
        t_rng = _fmt_rng(ex["total_min"], ex["total_max"])
        t_pct = _fmt_pct(ex.get("total_pct_min"), ex.get("total_pct_max"))
        lines.append(f"{prefix}合计：{t_rng}{t_pct} {ex.get('total_ko', '')}")
    if entry.get("eor_ko"):
        lines.append(f"{prefix}叠加回合末结算：{entry['eor_ko']}")
    return lines


class Chip(QLabel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAlignment(Qt.AlignCenter)
        self.font_px = 12

    def set_font_px(self, px: int):
        self.font_px = px
        self.setMinimumHeight(px * 2 + 12)

    def show_skill(self, name: str, element: str, revealed: bool = True, preview: dict | None = None):
        col = ELEMENT_COLOR.get(element, "#8a909c")
        sub_px = max(9, self.font_px - 2)
        title = name
        sub = ""
        tip = f"已释放：{name}" + (f"（{element}）" if element else "")
        if preview:
            ctr = preview.get("counter")
            traits = preview.get("traits") or []
            t_s = f" [{'·'.join(traits)}]" if traits else ""
            if preview.get("min") is not None:
                ex = preview.get("extra")
                rng = _fmt_rng(preview["min"], preview["max"])
                ko_txt, ko_key = _display_ko(preview)
                kc = KO_COLOR.get(ko_key, "#d6dce8")
                eff = preview.get("eff", 1.0)
                eff_s = f"×{eff:g} " if eff != 1.0 else ""
                if ex:
                    t_rng = _fmt_rng(ex["total_min"], ex["total_max"])
                    sub = (f'<br><span style="font-size:{sub_px}px;color:{kc};font-weight:normal;">'
                           f'{t_rng}<span style="color:#d2a8ff">✦</span></span>')
                else:
                    sub = f'<br><span style="font-size:{sub_px}px;color:{kc};font-weight:normal;">{eff_s}{rng}</span>'
                pct_s = _fmt_pct(preview.get("pct_min"), preview.get("pct_max"))
                hits_s = f'（{preview["hits"]}连击）' if (preview.get("hits") or 1) > 1 else ""
                tip += f"\n对我方预计伤害：{eff_s}{rng}{pct_s} {preview.get('ko', '')}{hits_s}{t_s}"
                for ln in _extra_tip_lines(preview, "  "):
                    tip += "\n" + ln
            elif preview.get("text"):
                short_txt = "变化" if "变化" in preview["text"] else preview["text"]
                sub = f'<br><span style="font-size:{sub_px}px;color:#7f8798;font-weight:normal;">{short_txt}</span>'
                tip += f"\n正常：{preview['text']}"
            if ctr and ctr.get("min") is not None:
                c_ex = ctr.get("extra")
                c_rng = _fmt_rng(ctr["min"], ctr["max"])
                _, c_ko_key = _display_ko(ctr)
                c_kc = KO_COLOR.get(c_ko_key, "#d6dce8")
                c_eff = ctr.get("eff", 1.0)
                base_eff = preview.get("eff", 1.0) if preview.get("min") is not None else 1.0
                c_eff_s = f"×{c_eff:g} " if (c_eff != 1.0 or c_eff != base_eff) else ""
                if c_ex:
                    ct_rng = _fmt_rng(c_ex["total_min"], c_ex["total_max"])
                    sub += (f'<br><span style="font-size:{sub_px}px;color:{c_kc};font-weight:normal;">'
                            f'<span style="color:#ffd479">应</span>{ct_rng}<span style="color:#d2a8ff">✦</span></span>')
                else:
                    sub += (f'<br><span style="font-size:{sub_px}px;color:{c_kc};font-weight:normal;">'
                            f'<span style="color:#ffd479">应</span>{c_eff_s}{c_rng}</span>')
                c_pct_s = _fmt_pct(ctr.get("pct_min"), ctr.get("pct_max"))
                c_extra = _counter_extra_note(ctr)
                c_t_s = t_s if preview.get("min") is None else ""
                tip += f"\n应对时预计伤害：{c_eff_s}{c_rng}{c_pct_s} {ctr.get('ko', '')}{c_extra}{c_t_s}"
                for ln in _extra_tip_lines(ctr, "  应对"):
                    tip += "\n" + ln
        if revealed:
            c = QColor(col)
            self.setStyleSheet(
                f"background:rgba({c.red()},{c.green()},{c.blue()},70);border:1px solid {col};"
                f"border-radius:4px;padding:2px 4px;font-weight:bold;")
        else:
            self.setStyleSheet("background:transparent;border:1px dashed #5a6378;border-radius:4px;padding:2px 4px;color:#9aa3b8;")
        self.setText(title + sub)
        self.setToolTip(tip)
        self.updateGeometry()

    def show_empty(self):
        self.setStyleSheet("background:transparent;border:1px dashed #3a4258;border-radius:4px;padding:2px 4px;color:#4a5268;")
        self.setText("")
        self.setToolTip("")
        self.updateGeometry()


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
        self.name.setMinimumWidth(78)
        self.eff = QLabel()
        self.eff.setMinimumWidth(34)
        self.dmg = QLabel()
        self.dmg.setMinimumWidth(116)
        self.ko = QLabel()
        self.ko.setMinimumWidth(56)
        self.ko.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        lay.addWidget(self.bar)
        lay.addWidget(self.name)
        lay.addWidget(self.eff)
        lay.addWidget(self.dmg, 1)
        lay.addWidget(self.ko)

    def set_preview(self, pv: dict | None):
        if not pv:
            self.hide()
            return
        self.show()
        col = ELEMENT_COLOR.get(pv.get("element"), "#777")
        self.bar.setStyleSheet(f"background:{col};border-radius:2px;")
        cost = pv.get("cost")
        self.name.setText(f'<b>{pv["name"]}</b>' + (f' <span style="color:#9aa3b8">⚡{cost}</span>' if cost is not None else ""))
        ctr = pv.get("counter")
        traits = pv.get("traits") or []
        if pv.get("min") is None and not (ctr and ctr.get("min") is not None):
            self.eff.setText("")
            self.dmg.setText(f'<span style="color:#8a909c">{pv.get("text") or "—"}</span>')
            self.ko.setText("")
            self.setToolTip(("触发特性：" + "、".join(traits)) if traits else "")
            return
        tips: list[str] = []
        if pv.get("min") is None and ctr:
            c_eff = ctr.get("eff", 1.0)
            c_rng = _fmt_rng(ctr["min"], ctr["max"])
            c_pct = _fmt_pct(ctr.get("pct_min"), ctr.get("pct_max"))
            c_ex_html = _extra_inline_html(ctr.get("extra"))
            c_ko_txt, c_ko_key = _display_ko(ctr)
            norm_txt = pv.get("text") or "变化"
            c_tail = c_ex_html if c_ex_html else f'<span style="color:#9aa3b8">{c_pct}</span>'
            self.eff.setText(f'<span style="color:#8a909c">—</span><br><span style="color:{_eff_color(c_eff)}">×{c_eff:g}</span>')
            self.dmg.setText(
                f'<span style="color:#8a909c">{norm_txt}</span><br>'
                f'<span style="color:#ffd479">应</span> <b>{c_rng}</b>{c_tail}')
            self.ko.setText(f'<span style="color:#8a909c">—</span><br><b style="color:{KO_COLOR.get(c_ko_key, "#c0c4cc")}">{c_ko_txt}</b>')
            tips.append(f"正常：{norm_txt}")
            tips.append(f"应对：×{c_eff:g} {c_rng}{c_pct} {ctr.get('ko', '')}{_counter_extra_note(ctr)}")
            tips.extend(_extra_tip_lines(ctr, "应对"))
        else:
            eff = pv.get("eff", 1.0)
            pct = _fmt_pct(pv.get("pct_min"), pv.get("pct_max"))
            rng = _fmt_rng(pv["min"], pv["max"])
            ex_html = _extra_inline_html(pv.get("extra"))
            ko_txt, ko_key = _display_ko(pv)
            tail = ex_html if ex_html else f"<span style='color:#9aa3b8'>{pct}</span>"
            hits_s = f'（{pv["hits"]}连击）' if (pv.get("hits") or 1) > 1 else ""
            if ctr and ctr.get("min") is not None:
                c_eff = ctr.get("eff", 1.0)
                c_rng = _fmt_rng(ctr["min"], ctr["max"])
                c_pct = _fmt_pct(ctr.get("pct_min"), ctr.get("pct_max"))
                c_ex_html = _extra_inline_html(ctr.get("extra"))
                c_ko_txt, c_ko_key = _display_ko(ctr)
                c_tail = c_ex_html if c_ex_html else f"<span style='color:#9aa3b8'>{c_pct}</span>"
                if c_eff != eff:
                    self.eff.setText(
                        f'<span style="color:{_eff_color(eff)}">×{eff:g}</span><br>'
                        f'<span style="color:{_eff_color(c_eff)}">×{c_eff:g}</span>')
                else:
                    self.eff.setText(f'<span style="color:{_eff_color(eff)}">×{eff:g}</span>')
                self.dmg.setText(
                    f"<b>{rng}</b>{tail}<br>"
                    f"<span style='color:#ffd479'>应</span> <b>{c_rng}</b>{c_tail}")
                self.ko.setText(
                    f'<b style="color:{KO_COLOR.get(ko_key, "#c0c4cc")}">{ko_txt}</b><br>'
                    f'<b style="color:{KO_COLOR.get(c_ko_key, "#c0c4cc")}">{c_ko_txt}</b>')
                tips.append(f"正常：×{eff:g} {rng}{pct} {pv.get('ko', '')}{hits_s}")
                tips.extend(_extra_tip_lines(pv, "正常"))
                tips.append(f"应对：×{c_eff:g} {c_rng}{c_pct} {ctr.get('ko', '')}{_counter_extra_note(ctr)}")
                tips.extend(_extra_tip_lines(ctr, "应对"))
            else:
                self.eff.setText(f'<span style="color:{_eff_color(eff)}">×{eff:g}</span>')
                self.dmg.setText(f"<b>{rng}</b>{tail}")
                self.ko.setText(f'<b style="color:{KO_COLOR.get(ko_key, "#c0c4cc")}">{ko_txt}</b>')
                if pv.get("extra") or pv.get("eor_ko") or hits_s:
                    tips.append(f"直伤：×{eff:g} {rng}{pct} {pv.get('ko', '')}{hits_s}")
                    tips.extend(_extra_tip_lines(pv))
        if traits:
            tips.append("触发特性：" + "、".join(traits))
        self.setToolTip("\n".join(tips))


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
