"""六维面板计算（支持任意等级，含 Lv60 及局内突破 >60 临时等级；公式来自 ATTR_GLOBAL_CONFIG + GROW_LEVEL_CONF）。"""
from __future__ import annotations

import math

from .constants import NATURES, STAT_LABEL, STATS, nature_multiplier


def js_round(x: float) -> int:
    return int(math.floor(x + 0.5))


def _up(u: float, a: float) -> int:
    r = math.floor(u)
    if a == 0 and abs(u - r - 0.5) < 2.220446049250313e-16 * max(100.0, abs(u)):
        return r + 1 if r % 2 == 0 else r
    return js_round(u)


def calc_stat(kind: str, race: int, display_iv: int = 60, nature_mult: float = 1.0, level: int = 60) -> int:
    iv = min(100.0, max(0.0, float(display_iv)))
    a = iv / 6.0
    lv = max(1, int(level or 60))
    if kind == "hp":
        coef = ((lv + 25) * 2) / 100.0  # Lv60 -> 1.7
        f = _up(coef * (race + 3 * a), a) + (10 + lv)  # Lv60 -> +70
        return js_round(f * nature_mult) + 100
    coef = (lv + 50) / 100.0  # Lv60 -> 1.1
    f = _up(coef * (race + 3 * a), a) + 10
    return js_round(f * nature_mult) + 50


def calc_stats(race: dict, ivs: dict | None = None, nature_id: str = "neutral", level: int = 60) -> dict:
    ivs = ivs or {}
    return {k: calc_stat(k, race[k], ivs.get(k, 60), nature_multiplier(nature_id, k), level=level) for k in STATS}


def stat_bounds(kind: str, race: int, level: int = 60) -> tuple:
    """(最小值, 满个体中性, 最大值)：最小=0个体且-10%性格，最大=满个体且+20%性格。"""
    return (
        calc_stat(kind, race, 0, 0.9, level=level),
        calc_stat(kind, race, 60, 1.0, level=level),
        calc_stat(kind, race, 60, 1.2, level=level),
    )


def infer_hp_candidates(race_hp: int, observed_max_hp: int, level: int = 60) -> list[tuple]:
    """由实测最大生命反推 [(性格倍率, 个体点数)]（个体点数 0..60 全部枚举）。"""
    out = []
    for mult in (0.9, 1.0, 1.2):
        for iv in range(0, 61):
            if calc_stat("hp", race_hp, iv, mult, level=level) == observed_max_hp:
                out.append((mult, iv))
    return out


def hp_nature_hint(race_hp: int, observed_max_hp: int, level: int = 60) -> str:
    c = infer_hp_candidates(race_hp, observed_max_hp, level=level)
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


class NatureEstimator:
    """基于 31 种性格 × 0..60 离散个体的联合约束传播模型（支持任意等级与局内临时等级动态重算）。

    核心原理：
    - 精灵只有唯一一个性格 n ∈ NATURES（31 种），它同时决定六维各自的性格倍率 m ∈ {0.9, 1.0, 1.2}；
    - 任一维度（最大生命、受击防御、攻击物/魔攻、先后手速度）一旦排除某个性格倍率，
      对应性格立刻从 possible_natures 中淘汰，并联动收窄其余所有维度的取值区间；
    - 局内发生临时等级变化时，调用 set_level(new_level) 保持已收窄的性格与个体，按新等级重算六维；
    - 若某次观测与当前候选集无交集（如存在未建模机制/Buff），自动原子回滚不破坏状态。
    """

    def __init__(self, race: dict, level: int = 60):
        self.race = dict(race)
        self.level: int = max(1, int(level or 60))
        self.possible_natures: set[str] = set(NATURES.keys())
        self.valid_ivs: dict[str, dict[float, set[int]]] = {
            k: {m: set(range(0, 61)) for m in (0.9, 1.0, 1.2)}
            for k in STATS
        }
        self._val_cache: dict[tuple[str, float, int], int] = {}
        self._rebuild_cache()

    def _rebuild_cache(self) -> None:
        lv = self.level
        self._val_cache = {
            (k, m, iv): calc_stat(k, self.race[k], iv, m, level=lv)
            for k in STATS for m in (0.9, 1.0, 1.2) for iv in range(0, 61)
        }

    def set_level(self, new_level: int) -> None:
        lv = max(1, int(new_level or 60))
        if lv != self.level:
            self.level = lv
            self._rebuild_cache()

    def _active_mults(self, stat: str, natures: set[str] | None = None) -> set[float]:
        ns = self.possible_natures if natures is None else natures
        return {nature_multiplier(n, stat) for n in ns}

    def possible_values(self, stat: str) -> set[int]:
        out: set[int] = set()
        for m in self._active_mults(stat):
            for iv in self.valid_ivs[stat][m]:
                out.add(self._val_cache[(stat, m, iv)])
        return out

    def ranges(self) -> dict[str, list[int]]:
        res: dict[str, list[int]] = {}
        for k in STATS:
            if k == "hp":
                continue
            vals = self.possible_values(k)
            if vals:
                res[k] = [min(vals), max(vals)]
        return res

    def observe_max_hp(self, observed_max_hp: int) -> bool:
        if not observed_max_hp or observed_max_hp <= 0:
            return False
        return self.observe_stat_values("hp", {int(observed_max_hp)})

    def observe_stat_values(self, stat: str, allowed_values: set[int]) -> bool:
        """用某维度的合法整数面板集合收束对应个体与候选性格（无解时原子回滚并返回 False）。"""
        if stat not in self.valid_ivs or not allowed_values:
            return False
        new_iv_map: dict[float, set[int]] = {}
        for m in (0.9, 1.0, 1.2):
            new_iv_map[m] = {
                iv for iv in self.valid_ivs[stat][m]
                if self._val_cache[(stat, m, iv)] in allowed_values
            }
        new_natures = {
            n for n in self.possible_natures
            if new_iv_map[nature_multiplier(n, stat)]
        }
        if not new_natures:
            return False  # 无解保护：绝不把状态收束成空集
        self.valid_ivs[stat] = new_iv_map
        self.possible_natures = new_natures
        return True

    def set_nature(self, nature_id: str) -> None:
        if nature_id not in NATURES:
            return
        self.possible_natures = {nature_id}
        # 若该性格某维此前被旧观测清空，重置为 0..60 以保证手动指定总有效
        for k in STATS:
            m = nature_multiplier(nature_id, k)
            if not self.valid_ivs[k][m]:
                self.valid_ivs[k][m] = set(range(0, 61))

    def summary(self) -> tuple[str, str]:
        """返回 (简短性格标签, 悬浮详情提示)。"""
        ns = self.possible_natures
        if not ns:
            return "未知", ""
        ordered = sorted((NATURES[nid] for nid in ns), key=lambda n: n["name"])
        names_preview = [n["name"] for n in ordered[:8]]
        if len(ordered) > 8:
            names_preview.append(f"等{len(ordered)}种")
        tip = f"剩余可能性格({len(ordered)})：" + "、".join(names_preview)

        if len(ordered) == 1:
            n = ordered[0]
            return f"性格:{n['name']}", tip

        ups = {NATURES[nid]["up"] for nid in ns}
        downs = {NATURES[nid]["down"] for nid in ns}
        if len(ups) == 1 and None not in ups:
            st_lbl = STAT_LABEL[next(iter(ups))]
            return f"+{st_lbl}({len(ordered)})", tip
        if len(downs) == 1 and None not in downs:
            st_lbl = STAT_LABEL[next(iter(downs))]
            return f"-{st_lbl}({len(ordered)})", tip
        hp_mults = self._active_mults("hp")
        if hp_mults == {1.0} and len(ordered) < len(NATURES):
            return f"生命平({len(ordered)})", tip
        return "", tip
