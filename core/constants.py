"""常量：属性、性格、主题色。"""
from __future__ import annotations

# 游戏内 unit_type / skill_dam_type 数字 -> 属性名（与 ROCK 数据交叉验证）
ELEMENT_BY_ID = {
    2: "普通", 3: "草", 4: "火", 5: "水", 6: "光", 8: "地", 9: "冰", 10: "龙",
    11: "电", 12: "毒", 13: "虫", 14: "武", 15: "翼", 16: "萌", 17: "幽",
    18: "恶", 19: "机械", 20: "幻",
}
ELEMENTS = ["普通", "草", "火", "水", "光", "地", "冰", "龙", "电", "毒", "虫", "武", "翼", "萌", "幽", "恶", "机械", "幻"]

# 英文属性名 -> 中文属性名（用于 buff_mods.allowedMoveTypes 等校对字段）
ELEMENT_EN_TO_ZH = {
    "Normal": "普通", "Common": "普通", "Grass": "草", "Fire": "火", "Water": "水", "Light": "光",
    "Ground": "地", "Earth": "地", "Stone": "地", "Ice": "冰", "Dragon": "龙", "Electric": "电",
    "Poison": "毒", "Toxic": "毒", "Bug": "虫", "Insect": "虫", "Fighting": "武", "Fight": "武",
    "Wing": "翼", "Flying": "翼", "Cute": "萌", "Moe": "萌", "Ghost": "幽", "Demon": "恶",
    "Dark": "恶", "Mechanic": "机械", "Mechanical": "机械", "Phantom": "幻", "Illusion": "幻",
}

ELEMENT_COLOR = {
    "普通": "#9aa0a6", "草": "#5cb85c", "火": "#ef6a3a", "水": "#3b9ae1", "光": "#f2c94c",
    "地": "#b08a57", "冰": "#7fd6e8", "龙": "#7a5cf0", "电": "#f5d90a", "毒": "#a45cc9",
    "虫": "#9bbb2f", "武": "#d9534f", "翼": "#7fb0e8", "萌": "#f79bc5", "幽": "#6b5b9a",
    "恶": "#5a4a5e", "机械": "#8a99a8", "幻": "#c06be0",
}

STATS = ("hp", "physicalAttack", "magicalAttack", "physicalDefense", "magicalDefense", "speed")
STAT_LABEL = {
    "hp": "生命", "physicalAttack": "物攻", "magicalAttack": "魔攻",
    "physicalDefense": "物防", "magicalDefense": "魔防", "speed": "速度",
}

# (id, 名称, 加成属性, 减益属性)  —— 与 ROCK Vf 表一致：+20% / -10%
_NATURE_ROWS = [
    ("bold", "大胆", "physicalAttack", "physicalDefense"),
    ("adamant", "固执", "physicalAttack", "magicalAttack"),
    ("naughty", "调皮", "physicalAttack", "magicalDefense"),
    ("brave", "勇敢", "physicalAttack", "speed"),
    ("defiant", "逞强", "physicalAttack", "hp"),
    ("steady", "稳重", "physicalDefense", "physicalAttack"),
    ("naive", "天真", "physicalDefense", "magicalAttack"),
    ("lazy", "懒散", "physicalDefense", "magicalDefense"),
    ("relaxed", "悠闲", "physicalDefense", "speed"),
    ("frank", "坦率", "physicalDefense", "hp"),
    ("smart", "聪明", "magicalAttack", "physicalAttack"),
    ("focused", "专注", "magicalAttack", "physicalDefense"),
    ("paranoid", "偏执", "magicalAttack", "magicalDefense"),
    ("calm", "冷静", "magicalAttack", "speed"),
    ("rational", "理性", "magicalAttack", "hp"),
    ("vigilant", "警惕", "magicalDefense", "physicalAttack"),
    ("gentle", "温顺", "magicalDefense", "physicalDefense"),
    ("shy", "害羞", "magicalDefense", "magicalAttack"),
    ("cautious", "慎重", "magicalDefense", "speed"),
    ("anxious", "焦虑", "magicalDefense", "hp"),
    ("timid", "胆小", "speed", "physicalAttack"),
    ("hasty", "急躁", "speed", "physicalDefense"),
    ("cheerful", "开朗", "speed", "magicalAttack"),
    ("rash", "莽撞", "speed", "magicalDefense"),
    ("enthusiastic", "热情", "speed", "hp"),
    ("silent", "沉默", "hp", "physicalAttack"),
    ("melancholy", "忧郁", "hp", "physicalDefense"),
    ("peaceful", "平和", "hp", "magicalAttack"),
    ("careless", "粗心", "hp", "magicalDefense"),
    ("grounded", "踏实", "hp", "speed"),
]

NATURES: dict[str, dict] = {"neutral": {"id": "neutral", "name": "普通", "up": None, "down": None}}
for _id, _name, _up, _down in _NATURE_ROWS:
    NATURES[_id] = {"id": _id, "name": _name, "up": _up, "down": _down}
NATURE_BY_NAME = {n["name"]: n for n in NATURES.values()}


def nature_multiplier(nature_id: str, stat: str) -> float:
    n = NATURES.get(nature_id) or NATURES["neutral"]
    if n["up"] == stat:
        return 1.2
    if n["down"] == stat:
        return 0.9
    return 1.0


# 战斗协议里 actor_side：1=我方 401=敌方（见 rkpp_proto_core.SIDE_NAMES）
SIDE_MY = 1
SIDE_ENEMY = 401

DEFAULT_LEVEL = 60

# all.pb WeatherType 枚举 -> 中文天气名
WEATHER_NAMES = {
    0: "",
    1: "晴天",
    2: "阴天",
    3: "小雨",
    4: "暴雨",
    5: "暴风雪",
    6: "沙暴",
    7: "大雾",
    8: "异常",
    9: "下雪",
    10: "",
    11: "噩梦",
    12: "微噩梦",
    13: "特殊噩梦",
    14: "雷暴",
    15: "永夜",
    16: "流星",
    17: "流星雨",
    18: "逆转传说",
}
