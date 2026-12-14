"""确定性伤害引擎：k0-damage.js (Math.fround 全程 float32) 的 1:1 Python 移植。"""
from __future__ import annotations

import math

import numpy as np


def f32(x) -> float:
    return float(np.float32(x))


def js_round(x: float) -> int:
    return int(math.floor(x + 0.5))


def _num(v, default=0.0):
    """Number(v || 0) 语义。"""
    if v is None or v is False or v == "" or v == 0:
        return float(default) if v is None or v == "" or v is False else 0.0
    return float(v)


def normalize_level(v) -> int:
    if v is None or v == "" or isinstance(v, bool):
        return 60
    try:
        lv = float(v)
    except (TypeError, ValueError):
        return 60
    return int(lv) if lv == int(lv) and lv >= 1 else 60


def level_term(v) -> float:
    lv = normalize_level(v)
    return f32(f32(f32(f32(lv) * f32(45)) / f32(100)) + f32(10))


def percent_factor(a) -> float:
    i = f32(float(a or 0))
    if i >= 0:
        return f32(1 + f32(i / 100))
    return f32(1 / f32(1 + f32(abs(i) / 100)))


def damage_percent_factor(a) -> float:
    return max(0.0, f32(1 + f32(f32(float(a or 0)) / 100)))


def canonical_percent_value(a, i) -> float:
    return max(1.0, f32(f32(max(0.0, float(a or 0))) * percent_factor(i)))


def damage_percent_steps(s: dict) -> list:
    arr = s.get("damageMultiplierPercents")
    c = [float(x) for x in arr] if isinstance(arr, (list, tuple)) else []
    if c:
        return [x for x in [min(0.0, float(s.get("effectivePowerPercent") or 0)), *c] if x != 0]
    n = min(0.0, float(s.get("effectivePowerPercent") or 0)) + float(s.get("powerPercent") or 0)
    return [n] if n else []


def _nz(d: dict, *keys, default=1.0) -> float:
    for k in keys:
        v = d.get(k)
        if v is not None:
            return float(v)
    return default


def damage(attack, defense, power, effectiveness, stab=False, opts: dict | None = None) -> dict:
    s = opts or {}
    z = max(1.0, f32(float(power or 0) + float(s.get("flatPowerBonus") or 0)))
    y = float(s.get("effectivePowerPercent") or 0)
    h = max(0.0, y)
    f = float(max(1, math.floor(f32(z * percent_factor(h))))) if h > 0 else z
    C = canonical_percent_value(attack, float(s.get("attackModifierPercent") or 0))
    O = canonical_percent_value(defense, float(s.get("defenseModifierPercent") or 0))
    q = max(1, js_round(float(s.get("hitCount") or 1)))
    w = f32(C / f32(f32(41) * O))
    S = f32(f32(f * level_term(s.get("attackerLevel"))) * w)
    D = [
        max(0.0, float(1 if effectiveness is None else effectiveness)),
        1.25 if stab else 1.0,
        *[max(0.0, damage_percent_factor(A)) for A in damage_percent_steps(s)],
        max(0.0, _nz(s, "displayMiscMultiplier")),
        max(0.0, _nz(s, "attackerIndependentMultiplier", "finalMultiplier")),
        max(0.0, _nz(s, "defenderIndependentMultiplier")),
    ]
    N = []
    R = []
    for _ in range(q):
        M = S
        for I in D:
            M = f32(M * f32(I))
        R.append(M)
        N.append(max(0, math.floor(M)))
    E = max(0, math.floor(float(s.get("extraDamage") or 0)))
    B = max(1, js_round(float(s.get("uses") or 1)))
    L = (sum(N) + E) * B
    return {
        "min": L, "max": L, "hitCount": q, "perHit": N[0] if N else 0, "segmentDamages": N,
        "attack": C, "defense": O, "effectivePower": f, "rawPerHit": S, "unflooredPerHit": R[0] if R else 0,
        "multiplierSteps": D, "uses": B, "extraDamage": E,
    }


def damage_range(attack, def_min, def_max, power, effectiveness, stab=False, opts=None) -> tuple:
    """防御为区间时：返回 (min, max)。防御越高伤害越低。"""
    lo = damage(attack, def_max, power, effectiveness, stab, opts)
    hi = damage(attack, def_min, power, effectiveness, stab, opts)
    return min(lo["min"], hi["max"]), max(lo["min"], hi["max"])


def ko_label(dmg_min: int, dmg_max: int, hp: int) -> str:
    if hp <= 0:
        return ""
    if dmg_min >= hp:
        return "必杀"
    if dmg_max >= hp:
        return "可能斩杀"
    if dmg_min * 2 >= hp:
        return "2击杀"
    if dmg_max * 2 >= hp:
        return "可能2击"
    if dmg_min * 3 >= hp:
        return "3击杀"
    return "3击+"


def narrow_defense(observed: int, attack, power, effectiveness, stab, opts, lo: int, hi: int) -> tuple | None:
    """已知一次实测伤害 → 收窄守方防御到 [lo, hi] 内能产出该伤害的取值范围；无解返回 None。"""
    ok = [d for d in range(max(1, lo), hi + 1) if damage(attack, d, power, effectiveness, stab, opts)["min"] == observed]
    return (min(ok), max(ok)) if ok else None


def narrow_attack(observed: int, defense, power, effectiveness, stab, opts, lo: int, hi: int) -> tuple | None:
    ok = [a for a in range(max(1, lo), hi + 1) if damage(a, defense, power, effectiveness, stab, opts)["min"] == observed]
    return (min(ok), max(ok)) if ok else None
