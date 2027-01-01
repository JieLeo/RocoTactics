"""暗色半透明玻璃风格。"""

FONT = '"Microsoft YaHei UI", "Segoe UI", sans-serif'

def build_qss(font_px: int = 12) -> str:
    return f"""
* {{ font-family: {FONT}; font-size: {font_px}px; color: #e8ecf3; }}
QLabel {{ background: transparent; }}
QToolButton, QPushButton {{ background: rgba(255,255,255,18); border: 1px solid rgba(255,255,255,30);
    border-radius: 5px; padding: 1px 6px; color: #e8ecf3; }}
QToolButton:hover, QPushButton:hover {{ background: rgba(255,255,255,45); }}
QToolButton#active, QPushButton#active {{ border: 1px solid #6fd3ff; background: rgba(111,211,255,45); }}
QMenu {{ background: #1b2130; border: 1px solid #3a4560; color: #e8ecf3; }}
QMenu::item:selected {{ background: #34507a; }}
QDialog, QListWidget, QLineEdit, QComboBox {{ background: #1b2130; color: #e8ecf3; border: 1px solid #3a4560; }}
QFrame#card {{ background: rgba(255,255,255,12); border: 1px solid rgba(255,255,255,22); border-radius: 7px; }}
"""


QSS = build_qss(12)

KO_COLOR = {"必杀": "#4cd964", "可能斩杀": "#c6e04a", "含结算必杀": "#4cd964", "含结算可能杀": "#c6e04a",
            "结算必杀": "#4cd964", "结算可杀": "#c6e04a",
            "2击杀": "#ffc34d", "可能2击": "#ffa94d",
            "3击杀": "#c0c4cc", "3击+": "#8a909c", "变化技能": "#8a909c"}

BG = (16, 20, 30, 222)
