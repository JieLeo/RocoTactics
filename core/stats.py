"""六维面板计算（Lv60，公式取自 ROCK 的 dp()）。"""
from __future__ import annotations

import math

from .constants import NATURES, STATS, nature_multiplier


def js_round(x: float) -> int:
    return int(math.floor(x + 0.5))


def _up(u: float, a: float) -> int:
    r = math.floor(u)
    if a == 0 and abs(u - r - 0.5) < 2.220446049250313e-16 * max(100.0, abs(u)):
        return r + 1 if r % 2 == 0 else r
    return js_round(u)


def calc_stat(kind: str, race: int, display_iv: int = 60, nature_mult: float = 1.0) -> int:
    iv = min(100.0, max(0.0, float(display_iv)))
    a = iv / 6.0
    if kind == "hp":
        f = _up(1.7 * (race + 3 * a), a) + 70
        return js_round(f * nature_mult) + 100
    f = _up(1.1 * (race + 3 * a), a) + 10
    return js_round(f * nature_mult) + 50


def calc_stats(race: dict, ivs: dict | None = None, nature_id: str = "neutral") -> dict:
    ivs = ivs or {}
    return {k: calc_stat(k, race[k], ivs.get(k, 60), nature_multiplier(nature_id, k)) for k in STATS}


def stat_bounds(kind: str, race: int) -> tuple:
    """(最小值, 满个体中性, 最大值)：最小=0个体且-10%性格，最大=满个体且+20%性格。"""
    return (calc_stat(kind, race, 0, 0.9), calc_stat(kind, race, 60, 1.0), calc_stat(kind, race, 60, 1.2))


def infer_hp_candidates(race_hp: int, observed_max_hp: int) -> list[tuple]:
    """由实测最大生命反推 [(性格倍率, 个体点数)]（个体点数 0..60 全部枚举）。"""
    out = []
    for mult in (0.9, 1.0, 1.2):
        for iv in range(0, 61):
            if calc_stat("hp", race_hp, iv, mult) == observed_max_hp:
                out.append((mult, iv))
    return out


def hp_nature_hint(race_hp: int, observed_max_hp: int) -> str:
    c = infer_hp_candidates(race_hp, observed_max_hp)
    mults = {m for m, _ in c}
    if not c:
        return "未知"
    if mults == {1.2}:
        return "生命+"
    if mults == {0.9}:
        return "生命-"
    if mults == {1.0}:
        return "生命无修正"
    return "待定"
