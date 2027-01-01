"""单局战斗状态机：记录双方阵容/血量/能量/Buff/已暴露技能，并由实测数据收窄对手面板。

输入：规范化事件 dict（见 on_event）；输出：snapshot() 返回给 UI 的纯 dict。
"""
from __future__ import annotations

import math
import re
import threading
from dataclasses import dataclass, field

from . import damage as dmg
from . import stats as st
from . import traits as trt
from .constants import DEFAULT_LEVEL, ELEMENT_EN_TO_ZH, STATS, WEATHER_NAMES
from .database import Pet, RocoDatabase

# 战斗 stats 列表顺序（属性 ID 1..6）
_STAT_ORDER = ("hp", "physicalAttack", "magicalAttack", "physicalDefense", "magicalDefense", "speed")


@dataclass
class PetState:
    side: str
    slot: int
    pet_id: int | None = None
    name: str = "?"
    level: int = DEFAULT_LEVEL
    types: tuple = ()
    pet: Pet | None = None
    max_hp: int = 0
    cur_hp: int = 0
    shield: int = 0
    energy: int | None = None
    alive: bool = True
    extra_types: tuple = ()  # 局内动态附加系别 (extra_sdt)
    known: dict = field(default_factory=dict)  # 精确面板（我方/协议直接给出）
    ranges: dict = field(default_factory=dict)  # stat -> [lo, hi]（对手推算）
    estimator: st.NatureEstimator | None = None  # 对手 31性格×0..60个体 联合约束模型
    skills: list = field(default_factory=list)  # 我方：已装备技能；对手：仅本局已实际释放的主动技能
    buffs: dict = field(default_factory=dict)  # buff_id -> 层数
    hp_hint: str = ""
    seen_active: bool = False
    notes: list = field(default_factory=list)
    base_level: int = DEFAULT_LEVEL
    level_gained: int = 0
    max_energy: int = 10

    @property
    def all_types(self) -> tuple:
        if not self.extra_types:
            return self.types
        out = list(self.types)
        for t in self.extra_types:
            if t and t not in out:
                out.append(t)
        return tuple(out)


class BattleTracker:
    def __init__(self, db: RocoDatabase):
        self.db = db
        self.lock = threading.RLock()
        self.reset()

    # ------------------------------------------------------------ 基础
    def reset(self) -> None:
        with self.lock:
            self.team = {"my": [], "enemy": []}
            self.active = {"my": None, "enemy": None}
            self.round = 0
            self.weather_id = 0
            self.weather_expire_round = 0
            self.weather = ""
            self.phase = "待机"
            self.last_event = ""
            self.casts: list = []  # 本回合 (side, skill_id)
            self.defending: set[str] = set()  # 本回合进入防御姿态的阵营
            self.defend_stance: dict[str, tuple[float | None, bool]] = {}  # side -> (固定减伤百分比或None, 是否锁1血)
            self.round_elements: set[str] = set()  # 本回合双方使用过的技能系别
            self.last_round_elements: set[str] = set()  # 上回合双方使用过的技能系别（热成像/冷光源）
            self.area_buff_ids: set[int] = set()  # 协议动态标记的 BGS_AREA(26) 场地印记 ID
            self._speed_done_round: int | None = None
            self.log: list = []
            self.finished = False
            self.version = 0

    def _note(self, text: str) -> None:
        self.last_event = text
        self.log.append(text)
        if len(self.log) > 40:
            self.log.pop(0)

    def _pet_state(self, side: str, p: dict, slot: int, *, observed_hp: bool = True) -> PetState:
        pet = self.db.get_pet(p.get("pet_id")) or (self.db.find_pet(p.get("name", "")) if p.get("name") else None)
        base_lv = int(p.get("base_level") or p.get("level") or DEFAULT_LEVEL)
        eff_lv = int(p.get("level") or base_lv)
        ps = PetState(
            side=side, slot=slot, pet_id=p.get("pet_id") or (pet.id if pet else None),
            name=p.get("name") or (pet.name if pet else "?"),
            level=eff_lv, base_level=base_lv, level_gained=max(0, eff_lv - base_lv),
            pet=pet, types=tuple(p.get("types") or (pet.types if pet else ())),
        )
        ps.max_hp = int(p.get("max_hp") or 0)
        ps.cur_hp = int(p.get("current_hp") if p.get("current_hp") is not None else ps.max_hp)
        ps.shield = max(0, int(p.get("shield") or 0))
        ps.energy = p.get("energy")
        ps.max_energy = int(p.get("max_energy") or (pet.max_energy if pet else 10))
        ps.extra_types = tuple(p.get("extra_types") or ())
        # 敌方技能槽绝不由进场/状态包预填，只记录本局实际释放过的主动技能
        ps.skills = [int(x) for x in (p.get("skills") or [])][:4] if side == "my" else []
        stats = p.get("stats") or []
        if len(stats) >= 6 and all(isinstance(x, (int, float)) and x > 0 for x in stats[:6]):
            ps.known = dict(zip(_STAT_ORDER, (int(x) for x in stats[:6])))
            ps.max_hp = ps.max_hp or ps.known["hp"]
            ps.cur_hp = ps.cur_hp or ps.max_hp
        if side == "enemy":
            self._init_ranges(ps, observed_hp=observed_hp)
        if ps.pet and ps.max_hp:
            hint = st.hp_nature_hint(ps.pet.race["hp"], ps.max_hp, level=ps.level)
            if hint != "未知":
                ps.hp_hint = hint
        return ps

    def _init_ranges(self, ps: PetState, *, observed_hp: bool = True) -> None:
        if not ps.pet or ps.known:
            return
        lv = max(1, int(ps.level or DEFAULT_LEVEL))
        ps.estimator = st.NatureEstimator(ps.pet.race, level=lv)
        if observed_hp and ps.max_hp:
            ps.estimator.observe_max_hp(ps.max_hp)
        ps.ranges = ps.estimator.ranges()

    def _apply_level_update(self, ps: PetState, new_level: int, *, has_server_stats: bool = False) -> None:
        """同步局内临时等级变化（含 >60 级），并联动刷新面板区间与已知面板。"""
        lv = max(1, int(new_level or DEFAULT_LEVEL))
        old_lv = max(1, int(ps.level or DEFAULT_LEVEL))
        if lv == old_lv:
            return
        if lv > old_lv:
            ps.level_gained += (lv - old_lv)
        ps.level = lv
        if ps.estimator is not None:
            ps.estimator.set_level(lv)
            ps.ranges = ps.estimator.ranges()
        elif ps.known and not has_server_stats:
            # 协议仅下发 temp_level 未附带新 battle_attr 时，按官方等级系数等比更新我方已知面板
            hp_ratio = (lv + 25) / (old_lv + 25)
            st_ratio = (lv + 50) / (old_lv + 50)
            for k in list(ps.known.keys()):
                v = ps.known[k]
                if k == "hp":
                    ps.known[k] = max(1, int(round((v - 100) * hp_ratio + 100)))
                else:
                    ps.known[k] = max(1, int(round((v - 50) * st_ratio + 50)))
        if ps.pet and ps.max_hp:
            hint = st.hp_nature_hint(ps.pet.race["hp"], ps.max_hp, level=ps.level)
            if hint != "未知":
                ps.hp_hint = hint

    def clear_buffs(self, side: str | None = None) -> None:
        with self.lock:
            for s in ([side] if side else ["my", "enemy"]):
                for p in self.team[s]:
                    p.buffs.clear()
            self.version += 1

    def _get(self, side: str, slot=None, pet_id=None) -> PetState | None:
        for p in self.team[side]:
            if (slot is not None and p.slot == slot) or (pet_id is not None and p.pet_id == pet_id):
                return p
        return None

    def _resolve_pet(self, side: str, slot=None) -> tuple[PetState | None, int | None]:
        """按逻辑 slot 优先定位精灵，其次按列表下标回退，最后回退到当前在场精灵。"""
        team = self.team[side]
        if slot is not None:
            ps = self._get(side, slot, None)
            if ps is not None:
                return ps, team.index(ps)
            if 0 <= int(slot) < len(team):
                idx = int(slot)
                return team[idx], idx
        idx = self.active[side]
        if idx is not None and 0 <= idx < len(team):
            return team[idx], idx
        return None, None

    def active_pet(self, side: str) -> PetState | None:
        i = self.active[side]
        return self.team[side][i] if i is not None and 0 <= i < len(self.team[side]) else None

    def _buff_scope(self, bid: int) -> str:
        bid_i = int(bid)
        if bid_i in self.area_buff_ids:
            return "area"
        return self.db.buff_scope(bid_i)

    def _handle_pet_switch_buffs(
        self,
        side: str,
        old_idx: int | None,
        new_idx: int | None,
        *,
        incoming_has_server_buffs: bool = False,
    ) -> None:
        """切宠/补宠时的三类 Buff 生命周期处理：
        1) 场地印记 (area / BGS_AREA=26)：从离场宠移出并留在场上，由新上场宠继承（除非服务端已全量下发新宠 Buff）；
        2) 临时 Buff (temp / is_clean_when_rest=1)：离场时自动清除；
        3) 随宠持久 Buff (persist / 如冻结、萌化、永久属性提升)：保留在原精灵身上，再次上场仍在。
        """
        if old_idx is None or new_idx is None or old_idx == new_idx:
            return
        team = self.team[side]
        if not (0 <= old_idx < len(team) and 0 <= new_idx < len(team)):
            return
        old_ps = team[old_idx]
        new_ps = team[new_idx]
        keep_stat_temp = bool(old_ps.pet and old_ps.pet.trait_id == 200353)  # 狐夹芙尾：属性增减益永久保留
        carried_area: dict[int, int] = {}
        kept: dict[int, int] = {}
        for bid, stk in old_ps.buffs.items():
            sc = self._buff_scope(bid)
            if sc == "area":
                carried_area[bid] = stk
            elif sc == "persist":
                kept[bid] = stk
            elif keep_stat_temp:
                mods = self.db.buff_mods(bid)
                if any(k in mods for k in ("phyAtkPercent", "magAtkPercent", "phyDefPercent", "magDefPercent", "speedPercent", "speedFlat")):
                    kept[bid] = stk
            # 其余 sc == "temp": 离场直接清除
        old_ps.buffs = kept
        if not incoming_has_server_buffs and carried_area:
            for bid, stk in carried_area.items():
                new_ps.buffs[bid] = stk

    def set_active(self, side: str, idx: int, *, rest_idx: int | None = None,
                   incoming_has_server_buffs: bool = False) -> None:
        with self.lock:
            if 0 <= idx < len(self.team[side]):
                old_idx = rest_idx if (rest_idx is not None and 0 <= rest_idx < len(self.team[side])) else self.active[side]
                if old_idx is not None and old_idx != idx:
                    self.defending.discard(side)
                    self.defend_stance.pop(side, None)
                self._handle_pet_switch_buffs(
                    side, old_idx, idx, incoming_has_server_buffs=incoming_has_server_buffs
                )
                self.active[side] = idx
                self.team[side][idx].seen_active = True
                self.version += 1

    def set_pet(self, side: str, idx: int, pet: Pet) -> None:
        """手动指定某位置的精灵（离线/补录）。"""
        with self.lock:
            while len(self.team[side]) <= idx:
                self.team[side].append(PetState(side, len(self.team[side])))
            ps = self._pet_state(side, {"pet_id": pet.id, "name": pet.name, "types": pet.types}, idx, observed_hp=False)
            if not ps.max_hp:
                ps.max_hp = st.calc_stat("hp", pet.race["hp"], 60, 1.0)
                ps.cur_hp = ps.max_hp
            if side == "my":
                ps.known = st.calc_stats(pet.race)
                ps.skills = self._default_skill_pick(pet)
            self.team[side][idx] = ps
            if self.active[side] is None:
                self.active[side] = idx
            self.version += 1

    def _default_skill_pick(self, pet: Pet, n: int = 4) -> list[int]:
        """手动补录我方精灵时，从学习池挑选默认 4 个技能：优先高威力攻击技，其次其余技能。"""
        pool = [self.db.get_skill(s) for s in pet.skill_pool]
        pool = [s for s in pool if s is not None]
        atk = sorted((s for s in pool if s.category in ("physical", "magical") and s.power > 0), key=lambda s: -s.power)
        rest = [s for s in pool if s not in atk]
        return [s.id for s in (atk + rest)[:n]]

    def set_nature(self, side: str, idx: int, nature_id: str) -> None:
        """手动设定对手性格 → 面板收窄到该性格（个体 0..60）。"""
        with self.lock:
            ps = self.team[side][idx]
            if not ps.pet:
                return
            if ps.estimator is not None:
                ps.estimator.set_nature(nature_id)
                ps.ranges = ps.estimator.ranges()
            else:
                from .constants import nature_multiplier
                for k in STATS:
                    if k == "hp":
                        continue
                    m = nature_multiplier(nature_id, k)
                    ps.ranges[k] = [
                        st.calc_stat(k, ps.pet.race[k], 0, m, level=ps.level or DEFAULT_LEVEL),
                        st.calc_stat(k, ps.pet.race[k], 60, m, level=ps.level or DEFAULT_LEVEL),
                    ]
            self.version += 1

    # ------------------------------------------------------------ 事件
    def on_event(self, ev: dict) -> None:
        with self.lock:
            fn = getattr(self, "_on_" + str(ev.get("kind")), None)
            if fn:
                fn(ev)
                self.version += 1

    @staticmethod
    def _apply_buffs_init(ps: PetState, raw_buffs) -> None:
        if isinstance(raw_buffs, dict):
            for bid, stk in raw_buffs.items():
                if int(stk) > 0:
                    ps.buffs[int(bid)] = int(stk)
        elif isinstance(raw_buffs, (list, tuple)):
            for bid in raw_buffs:
                ps.buffs[int(bid)] = ps.buffs.get(int(bid), 0) + 1

    @staticmethod
    def _pet_types(ps: PetState) -> tuple:
        return ps.all_types

    @staticmethod
    def _format_weather(raw) -> tuple[int, str]:
        if isinstance(raw, int):
            return raw, WEATHER_NAMES.get(raw, "")
        if isinstance(raw, str):
            s = raw.strip()
            if s.isdigit():
                wid = int(s)
                return wid, WEATHER_NAMES.get(wid, "")
            return 0, s
        return 0, ""

    def _on_battle_enter(self, ev: dict) -> None:
        keep_round = ev.get("round")
        self.reset()
        for side in ("my", "enemy"):
            active_idx = None
            for i, p in enumerate(ev.get(side) or []):
                ps = self._pet_state(side, p, i)
                for aid in (p.get("area_buff_ids") or []):
                    self.area_buff_ids.add(int(aid))
                self._apply_buffs_init(ps, p.get("buffs"))
                self.team[side].append(ps)
                if p.get("is_active") and active_idx is None:
                    active_idx = i
            if self.team[side]:
                self.active[side] = active_idx if active_idx is not None else 0
                self.team[side][self.active[side]].seen_active = True
        self.round = keep_round or 1
        self.weather_id, self.weather = self._format_weather(ev.get("weather"))
        self.phase = "对战中"
        self._note(f"进入战斗：我方{len(self.team['my'])}只 / 敌方{len(self.team['enemy'])}只")

    def _on_round_start(self, ev: dict) -> None:
        if ev.get("round"):
            self.round = int(ev["round"])
        else:
            self.round += 1
        if self.weather_expire_round and self.round > self.weather_expire_round:
            self.weather_id = 0
            self.weather = ""
            self.weather_expire_round = 0
        self.last_round_elements = set(self.round_elements)
        self.round_elements.clear()
        self.casts = []
        self.defending.clear()
        self.defend_stance.clear()
        self.phase = "选招中"

    def _on_weather_change(self, ev: dict) -> None:
        wid = int(ev.get("weather_id") or 0)
        self.weather_id, self.weather = self._format_weather(wid)
        self.weather_expire_round = int(ev.get("expire_round") or 0)
        if self.weather:
            self._note(f"天气变为 {self.weather}")
        else:
            self._note("天气消散")

    @staticmethod
    def _same_species(pid1, pid2) -> bool:
        if not pid1 or not pid2:
            return False
        a, b = int(pid1), int(pid2)
        if a >= 900_000_000:
            a %= 900_000_000
        if b >= 900_000_000:
            b %= 900_000_000
        return a == b

    def _on_pet_state(self, ev: dict) -> None:
        side = ev["side"]
        slot = ev.get("slot")
        is_evolve = bool(ev.get("evolve"))
        is_revive = bool(ev.get("revive"))
        refresh_skills = bool(ev.get("refresh_skills"))
        for aid in (ev.get("area_buff_ids") or []):
            self.area_buff_ids.add(int(aid))
        ps = self._get(side, slot, None) if slot is not None else self._get(side, None, ev.get("pet_id"))
        if not is_evolve and ps is not None and ev.get("pet_id") and ps.pet_id and not self._same_species(ev["pet_id"], ps.pet_id):
            ps = None  # 常规状态包绝不覆盖不同精灵；局内进化 (evolve=True) 才原地更新形态
        has_server_buffs = ev.get("buffs") is not None
        if ps is None:
            new_slot = slot if (slot is not None and self._get(side, slot, None) is None) else len(self.team[side])
            ps = self._pet_state(side, ev, new_slot)
            self._apply_buffs_init(ps, ev.get("buffs"))
            self.team[side].append(ps)
        else:
            if (is_evolve or ps.pet is None) and ev.get("pet_id"):
                pet = self.db.get_pet(ev["pet_id"])
                if pet:
                    ps.pet, ps.pet_id, ps.name, ps.types = pet, pet.id, ev.get("name") or pet.name, pet.types
                    if side == "enemy" and (is_evolve or not ps.ranges):
                        ps.ranges.clear()
                        self._init_ranges(ps)
                    if is_evolve:
                        ps.known.clear()
                        self._note(f"{'我方' if side == 'my' else '敌方'}进化为 {ps.name}")
            has_srv_stats = bool(ev.get("stats") and len(ev["stats"]) >= 6 and all(isinstance(x, (int, float)) and x > 0 for x in ev["stats"][:6]))
            if ev.get("level"):
                self._apply_level_update(ps, int(ev["level"]), has_server_stats=has_srv_stats)
            if has_srv_stats and (is_evolve or refresh_skills or not ps.known or ev.get("level")):
                stats = ev["stats"]
                ps.known = dict(zip(_STAT_ORDER, (int(x) for x in stats[:6])))
            if ev.get("skills") and side == "my" and (refresh_skills or not ps.skills):
                ps.skills = [int(x) for x in ev["skills"]][:4]
            if ev.get("extra_types") is not None:
                ps.extra_types = tuple(ev["extra_types"])
            if ev.get("max_hp"):
                ps.max_hp = int(ev["max_hp"])
                if ps.pet:
                    hint = st.hp_nature_hint(ps.pet.race["hp"], ps.max_hp, level=ps.level)
                    if hint != "未知":
                        ps.hp_hint = hint
                    if side == "enemy" and ps.estimator is not None:
                        if ps.estimator.observe_max_hp(ps.max_hp):
                            ps.ranges = ps.estimator.ranges()
            if ev.get("current_hp") is not None:
                ps.cur_hp = int(ev["current_hp"])
                if ps.max_hp > 0 or ev.get("max_hp"):
                    ps.alive = ps.cur_hp > 0
            if is_revive:
                ps.alive = True
                if ps.cur_hp <= 0 and ps.max_hp > 0:
                    ps.cur_hp = ps.max_hp
                self._note(f"{'我方' if side == 'my' else '敌方'}{ps.name} 复活")
            if ev.get("shield") is not None:
                ps.shield = max(0, int(ev["shield"]))
            if ev.get("energy") is not None:
                ps.energy = int(ev["energy"])
            if ev.get("max_energy") is not None:
                ps.max_energy = max(1, int(ev["max_energy"]))
            if has_server_buffs:
                ps.buffs.clear()
                self._apply_buffs_init(ps, ev["buffs"])
        if ev.get("active"):
            new_idx = self.team[side].index(ps)
            rest_slot = ev.get("rest_slot")
            rest_idx = None
            if rest_slot is not None:
                old_ps = self._get(side, rest_slot, None)
                if old_ps is not None:
                    rest_idx = self.team[side].index(old_ps)
            self.set_active(
                side, new_idx, rest_idx=rest_idx, incoming_has_server_buffs=has_server_buffs
            )
            self._note(f"{'我方' if side == 'my' else '敌方'}上场 {ps.name}")

    def _on_level_change(self, ev: dict) -> None:
        side, slot = ev["side"], ev.get("slot")
        ps, _ = self._resolve_pet(side, slot)
        new_lv = ev.get("level")
        if ps and new_lv:
            old_lv = ps.level
            self._apply_level_update(ps, int(new_lv))
            if ps.level != old_lv:
                self._note(f"{'我方' if side == 'my' else '敌方'}{ps.name} 等级变为 Lv.{ps.level}")

    def _on_energy_sync(self, ev: dict) -> None:
        side, slot = ev["side"], ev.get("slot")
        ps, _ = self._resolve_pet(side, slot)
        if not ps:
            return
        if ev.get("max_energy") is not None:
            ps.max_energy = max(1, int(ev["max_energy"]))
        if ev.get("energy") is not None:
            ps.energy = int(ev["energy"])

    def _on_skills_update(self, ev: dict) -> None:
        side, slot = ev["side"], ev.get("slot")
        if side != "my":
            return  # 敌方未释放技能绝不写入已确认技能槽
        ps, _ = self._resolve_pet(side, slot)
        if ps and ev.get("skills"):
            ps.skills = [int(x) for x in ev["skills"]][:4]

    def _on_skill_pos_change(self, ev: dict) -> None:
        side, slot = ev["side"], ev.get("slot")
        if side != "my":
            return  # 敌方技能槽只展示已释放暴露技能，不做预填/重排
        ps, _ = self._resolve_pet(side, slot)
        if not ps or not ps.skills:
            return
        moves = ev.get("moves") or []
        if not moves:
            return
        arr = list(ps.skills)
        # 多条重排（如 SHUFFLE_POS / 成对交换）按目标位置一次性落位，避免逐条交换的顺序依赖
        if len(moves) > 1:
            target = list(arr)
            while len(target) < 4:
                target.append(0)
            placed_ids: set[int] = set()
            placed_idx: set[int] = set()
            for mv in moves:
                sid = mv.get("skill_id")
                new_p = mv.get("new_pos")
                if not sid or new_p is None:
                    continue
                idx = int(new_p) - 1 if int(new_p) >= 1 else int(new_p)
                if 0 <= idx < 4:
                    target[idx] = int(sid)
                    placed_ids.add(int(sid))
                    placed_idx.add(idx)
            # 保留未在 moves 中出现的旧技能到剩余空位
            rem = [s for s in arr if s not in placed_ids]
            ri = 0
            for i in range(4):
                if i not in placed_idx:
                    if target[i] in placed_ids:
                        target[i] = rem[ri] if ri < len(rem) else 0
                        if ri < len(rem):
                            ri += 1
            ps.skills = [x for x in target if x][:4]
            return

        # 单条移动：与目标槽位互换
        mv = moves[0]
        sid = mv.get("skill_id")
        new_p = mv.get("new_pos")
        if new_p is None:
            return
        idx = int(new_p) - 1 if int(new_p) >= 1 else int(new_p)
        if not (0 <= idx < 4):
            return
        while len(arr) <= idx:
            arr.append(0)
        if sid and sid in arr:
            old_i = arr.index(sid)
            arr[old_i], arr[idx] = arr[idx], arr[old_i]
        elif sid:
            arr[idx] = int(sid)
        ps.skills = [x for x in arr if x][:4]

    def _on_skill_replace(self, ev: dict) -> None:
        side, slot = ev["side"], ev.get("slot")
        if side != "my":
            return  # 敌方技能状态/耗能刷新包绝不泄漏未释放技能为“已确定”
        if ev.get("sp_energy_skill"):
            return  # 额外愿力大招槽不覆盖常规 4 技能
        ps, _ = self._resolve_pet(side, slot)
        new_sid = ev.get("new_skill_id")
        if not ps or not new_sid:
            return
        new_sid = int(new_sid)
        old_sid = ev.get("old_skill_id")
        pos = ev.get("pos")
        is_wish = 7_700_000 <= new_sid < 7_800_000
        if old_sid and int(old_sid) in ps.skills:
            ps.skills[ps.skills.index(int(old_sid))] = new_sid
            return
        if pos is not None:
            pos_i = int(pos)
            # 常规技能槽 pos 为 1..4；pos=0（无槽位）或 >=5（额外愿力槽）绝不误覆盖 1 号位或追加进 4 槽
            if not (1 <= pos_i <= 4):
                return
            idx = pos_i - 1
            if 0 <= idx < len(ps.skills):
                ps.skills[idx] = new_sid
            elif not is_wish and len(ps.skills) < 4 and new_sid not in ps.skills:
                ps.skills.append(new_sid)

    def _on_switch(self, ev: dict) -> None:
        side = ev["side"]
        ps = self._get(side, ev.get("slot"), ev.get("pet_id"))
        if ps is not None:
            rest_idx = None
            if ev.get("rest_slot") is not None:
                old_ps = self._get(side, ev.get("rest_slot"), None)
                if old_ps is not None:
                    rest_idx = self.team[side].index(old_ps)
            self.set_active(side, self.team[side].index(ps), rest_idx=rest_idx)
            self._note(f"{'我方' if side == 'my' else '敌方'}换上 {ps.name}")

    _DEFENSE_PCT_RE = re.compile(r"减伤\s*(\d+)\s*%|受到(?:的)?伤害\s*[-－]\s*(\d+)\s*%|减少\s*(\d+)\s*%[^，。；]*伤害")

    @classmethod
    def _defense_reduction_info(cls, sk) -> tuple[float | None, bool]:
        """解析应对防御技能的固定减伤比例与是否含“致命伤保留1生命”。

        返回 (reduce_pct, endure_1hp)：
        - reduce_pct ∈ (0, 100)：可带入伤害公式进行精确反推；
        - reduce_pct is None：如 100% 减伤（无畏之心）或无固定百分比防御技，跳过反推。
        """
        if sk is None:
            return None, False
        desc = sk.desc or ""
        # 位置/条件额外减伤（如 相位移动 1/3 号位额外减伤40%）无法仅凭固定基值反推
        if "额外减伤" in desc:
            return None, False
        m = cls._DEFENSE_PCT_RE.search(desc)
        if not m:
            return None, False
        pct = float(next(g for g in m.groups() if g is not None))
        if pct <= 0 or pct >= 100:
            return None, False
        return pct, ("保留1生命" in desc)

    @staticmethod
    def _is_defense_skill(sk) -> bool:
        if sk is None or sk.category != "status":
            return False
        return ("防御" in sk.name or "减伤" in sk.desc or "抵挡" in sk.desc
                or "应对攻击" in sk.desc or "减少伤害" in sk.desc)

    # 非应对态的动态/条件威力关键词（检查“应对状态：”之前的正文，避免误拦已烘焙威力的 应对！突袭/偷袭/闪燃/愿力冲击 等）
    _VAR_POWER_KEYWORDS = (
        "消耗所有能量", "威力越高", "伤害越高", "威力会随机", "威力增益影响翻倍",
        "每失去", "每有1", "不造成伤害", "位于1号", "位于3号",
        "威力等于", "威力为两侧", "威力额外增加", "能耗每+1", "能耗每-1",
        "体重差", "20倍伤害", "选择：", "迸发：本次技能威力", "共鸣：本次技能威力",
        "散射：威力", "自己生命", "敌方生命", "若先于敌方", "若上回合", "若敌方",
        "若能量耗尽", "自己有减益", "自己获得萌化：本次技能威力", "天气为暴风雪时，本次技能威力",
        "蓄力期间", "消耗至少", "聚能至少", "攻击中毒目标时威力", "威力增加10*X",
        "每获得1种", "奉献：威力", "每次击败敌方",
    )
    _COUNTER_VAR_KEYWORDS = (
        "威力翻倍", "威力变为", "本次威力+", "本次技能威力+",
        "伤害翻倍", "攻击属性增益影响翻倍", "魔攻增益翻倍", "不受自身属性减益",
    )

    def _is_variable_power_skill(self, sk) -> bool:
        if sk is None or sk.power <= 1:
            return True
        desc = sk.desc or ""
        # 永久威力叠加（含 应对状态：本技能威力永久+50 如复燃）对后续施放均不可预测
        if "威力永久" in desc:
            return True
        parts = re.split(r"应对状态[：:]", desc, maxsplit=1)
        if any(k in parts[0] for k in self._VAR_POWER_KEYWORDS):
            return True
        if len(parts) > 1:
            after = parts[1]
            # 应对！虫击 等自带无视系别抵抗
            if "无视敌方系别抵抗" in after and sk.name.startswith("应对！"):
                return True
            if any(k in after for k in self._COUNTER_VAR_KEYWORDS):
                # 若存在独立烘焙好威力的配对 应对！技能（如 7020490/7020491 偷袭、77000xx/77001xx 愿力冲击），
                # 服务端会精确下发对应 skill_id，可直接按其 sk.power 反推；仅在未拆出不同威力时跳过
                sid = sk.id
                if 7_700_000 <= sid < 7_700_100:
                    other = self.db.get_skill(sid + 100)
                elif 7_700_100 <= sid < 7_700_200:
                    other = self.db.get_skill(sid - 100)
                else:
                    other = self.db.get_skill(sid - 1 if sk.name.startswith("应对！") else sid + 1)
                expected_name = sk.name[3:] if sk.name.startswith("应对！") else f"应对！{sk.name}"
                if other is None or other.name != expected_name or other.power == sk.power:
                    return True
        return False

    def _on_skill_cast(self, ev: dict) -> None:
        side = ev["side"]
        slot = ev.get("slot")
        is_preplay = bool(ev.get("is_preplay"))
        is_combo = bool(ev.get("is_combo"))
        is_interupt = bool(ev.get("is_interupt"))
        perform_type = ev.get("perform_type")  # 1=SPT_ACTIVE, 2=SPT_PASSIVE, 3=SPT_COUNTER
        is_non_active = is_preplay or (perform_type in (2, 3))
        ps, idx = self._resolve_pet(side, slot)
        if not is_non_active and idx is not None and idx != self.active[side]:
            # 若漏掉换宠包而由主动技能发现新上场精灵，走 set_active 触发三类 Buff 生命周期
            self.set_active(side, idx)
        elif not is_non_active and ps is not None:
            ps.seen_active = True
        sk = self.db.get_skill(ev.get("skill_id"))
        if ev.get("energy_after") is not None and ps:
            ps.energy = int(ev["energy_after"])
        elif ev.get("actual_cost_energy") is not None and ps and ps.energy is not None:
            ps.energy = max(0, int(ps.energy) - int(ev["actual_cost_energy"]))
        if is_non_active or is_interupt:
            # 入场预演、被动/反击技能或被打断的招式：不计入对手 4 技能槽、不参与先后手速度推断
            return
        if ps and sk:
            if sk.element:
                self.round_elements.add(sk.element)
            # 仅在敌方实际施放常规携带技能（排除 <100万 被动特性与 770xxxx 愿力大招）时写入已暴露 4 技能槽；
            # 702xxxx..719xxxx 常规 PvP 技能含先手-2（风隐 prio=3）与脱离技（prio=1），且将「应对！xxx」归并到原技能 ID 避免占 2 格
            is_regular_slot_skill = (
                (7_020_000 <= sk.id < 7_200_000)
                or (sk.id >= 1_000_000 and not (7_700_000 <= sk.id < 7_800_000) and sk.priority >= 4)
            )
            if side == "enemy" and is_regular_slot_skill:
                rec_sid = sk.id
                if sk.name.startswith("应对！"):
                    base_sk = self.db.get_skill(sk.id - 1)
                    if base_sk is not None and base_sk.name == sk.name[3:]:
                        rec_sid = base_sk.id
                if rec_sid not in ps.skills and len(ps.skills) < 4:
                    ps.skills.append(rec_sid)
            if self._is_defense_skill(sk):
                self.defending.add(side)
                self.defend_stance[side] = self._defense_reduction_info(sk)
        if not (is_combo and any(s == side for s, _ in self.casts)):
            self.casts.append((side, sk.id if sk else None))
        self.phase = "结算中"
        self._note(f"{'我方' if side == 'my' else '敌方'}{ps.name if ps else ''} 使用 {sk.name if sk else ev.get('skill_id')}")
        self._infer_speed()

    def _on_effect_apply(self, ev: dict) -> None:
        side, slot = ev["side"], ev.get("slot")
        ps, _ = self._resolve_pet(side, slot)
        bid = ev.get("effect_id")
        if bid and ev.get("is_area"):
            self.area_buff_ids.add(int(bid))
        if ps and bid:
            stack = ev.get("stack")
            if stack is not None:
                if int(stack) <= 0:
                    ps.buffs.pop(bid, None)
                else:
                    ps.buffs[bid] = int(stack)
            elif ev.get("change_type") != 2:
                ps.buffs[bid] = ps.buffs.get(bid, 0) + 1

    def _on_effect_remove(self, ev: dict) -> None:
        side, slot = ev["side"], ev.get("slot")
        ps, _ = self._resolve_pet(side, slot)
        if ps:
            ps.buffs.pop(ev.get("effect_id"), None)

    def _on_damage(self, ev: dict) -> None:
        target_side = ev["target_side"]
        att_side = ev.get("attacker_side") or ("my" if target_side == "enemy" else "enemy")
        tslot, aslot = ev.get("target_slot"), ev.get("attacker_slot")
        # 不再因伤害强行切换在场宠（防止后排波及/反伤把后排切到前台）
        tgt, _ = self._resolve_pet(target_side, tslot)
        att, _ = self._resolve_pet(att_side, aslot)
        d = ev.get("damage")
        hp_after = ev.get("hp_after")
        shield_after = ev.get("shield_after")
        if tgt is not None:
            if shield_after is not None:
                tgt.shield = max(0, int(shield_after))
            if hp_after is not None:
                tgt.cur_hp = int(hp_after)
                tgt.alive = tgt.cur_hp > 0
            elif d:
                tgt.cur_hp = max(0, tgt.cur_hp - int(d))
        sk = self.db.get_skill(ev.get("skill_id"))
        # 应对防御减伤判定：有精确固定减伤比例（50%~90%）时带入公式反推；
        # 仅当 100% 减伤 / 无固定比例 / 血气触发锁 1 血时跳过反推。
        extra_def_reduce = 0.0
        defend_ok = True
        if target_side in self.defend_stance:
            pct, endure_1hp = self.defend_stance[target_side]
            if pct is None or (endure_1hp and hp_after is not None and int(hp_after) <= 1):
                defend_ok = False
            else:
                # 若服务端已显式挂载防御姿态减伤 Buff（排除共鸣拟态/同调拟态/定向保护/冥龙之盾/力场护盾次回合等独立减伤 Buff），不重复叠加
                has_def_buff = bool(tgt) and any(
                    (
                        int(bid) in (20110031, 20110090)
                        or (
                            20110010 <= int(bid) <= 20110360
                            and (self.db.buffs.get(int(bid), {}).get("name") or "") in ("", "防御", "绝对防御")
                        )
                    )
                    and isinstance(self.db.buff_mods(bid).get("damageTakenPercent"), (int, float))
                    and self.db.buff_mods(bid)["damageTakenPercent"] < 0
                    for bid in tgt.buffs
                )
                if not has_def_buff:
                    extra_def_reduce = -float(pct)

        # 仅在有效数值伤害（非异常/溢出/未知防御/变威力技能）时反推对手面板
        dmg_change = ev.get("damage_change") or 0
        can_narrow = (
            d and int(d) > 0 and tgt and att and sk
            and sk.category in ("physical", "magical", "adaptive")
            and not self._is_variable_power_skill(sk)
            and not ev.get("is_critical")
            and not ev.get("has_shield")
            and not ev.get("execution")
            and not ev.get("is_miss")
            and defend_ok
            and dmg_change == 0
            and (hp_after is None or int(hp_after) > 0)
        )
        if can_narrow:
            self._narrow(att, tgt, sk, int(d), dam_type=ev.get("dam_type"), extra_dmg_taken_pct=extra_def_reduce)
        tag = " 暴击" if ev.get("is_critical") else (" 护盾" if ev.get("has_shield") else (" 斩杀" if ev.get("execution") else ""))
        self._note(f"{'我方' if att_side == 'my' else '敌方'}{att.name if att else ''} 对 {tgt.name if tgt else ''} 造成 {d}{tag} 伤害")

    def _on_defeat(self, ev: dict) -> None:
        side, slot = ev["side"], ev.get("slot")
        dead_type = int(ev.get("dead_type") or 0)
        ps, _ = self._resolve_pet(side, slot)
        if dead_type == 3:
            # BLOW_AWAY=3 为吹飞离场，并非阵亡
            if ps:
                self._note(f"{ps.name} 被吹飞离场")
            return
        if ps:
            ps.alive = False
            ps.cur_hp = 0
            ps.shield = 0
            self.defending.discard(side)
            self.defend_stance.pop(side, None)
            self._note(f"{ps.name} 倒下")

    def _on_battle_finish(self, ev: dict) -> None:
        self.finished = True
        self.phase = "结束:" + str(ev.get("result") or "")
        self._note("战斗结束 " + str(ev.get("result") or ""))

    # ------------------------------------------------------------ 推算
    def _buff_pct_steps(self, ps: PetState, key: str, *, move_element: str | None = None) -> list[float]:
        """按 Buff ID 分别返回各独立 Buff 的百分比修正（同 Buff 多层相加，不同 Buff 独立连乘，防止如 -80% 与 -20% 直接相加变免疫）。"""
        steps: list[float] = []
        cur_lv = ps.level or DEFAULT_LEVEL
        by_type_key = f"{key}ByType"
        for bid, n in ps.buffs.items():
            mods = self.db.buff_mods(bid)
            max_lv = mods.get("maxTargetLevel")
            if max_lv is not None and cur_lv >= int(max_lv):
                continue
            stacks = max(1, int(n))
            part = 0.0
            if move_element is not None:
                by_type = mods.get(by_type_key)
                if isinstance(by_type, dict):
                    tv = by_type.get(move_element)
                    if isinstance(tv, (int, float)):
                        part += tv * stacks
                allowed = mods.get("allowedMoveTypes")
                if allowed:
                    allowed_zh = {ELEMENT_EN_TO_ZH.get(str(x), str(x)) for x in allowed}
                    if move_element not in allowed_zh:
                        if part:
                            steps.append(part)
                        continue
            v = mods.get(key)
            if isinstance(v, (int, float)):
                part += v * stacks
            if part:
                steps.append(part)
        return steps

    def _buff_pct(self, ps: PetState, key: str, *, move_element: str | None = None) -> float:
        return sum(self._buff_pct_steps(ps, key, move_element=move_element))

    def _has_ignore_resist(self, att: PetState) -> bool:
        """检查攻方是否带有「无视系别抵抗」Buff（如 20642540 结网）。"""
        return any(bool(self.db.buff_mods(bid).get("ignoreResist")) for bid in att.buffs)

    def _is_physical(self, att: PetState, sk, dam_type: int | None = None) -> bool:
        if dam_type == 2:  # DT_PHY
            return True
        if dam_type == 3:  # DT_SPC
            return False
        if sk.category == "physical":
            return True
        if sk.category == "magical":
            return False
        # adaptive（如愿力冲击）：按攻方双攻较高项判定
        p_lo, p_hi, _ = self._stat_value(att, "physicalAttack")
        m_lo, m_hi, _ = self._stat_value(att, "magicalAttack")
        return (p_lo + p_hi) >= (m_lo + m_hi)

    def _stat_value(self, ps: PetState, stat: str) -> tuple:
        """返回 (lo, hi, exact:bool)，未含 Buff。"""
        if stat in ps.known:
            v = ps.known[stat]
            return v, v, True
        if stat in ps.ranges:
            lo, hi = ps.ranges[stat]
            return lo, hi, lo == hi
        if ps.pet:
            v = st.calc_stat(stat, ps.pet.race[stat], 60, 1.0, level=ps.level or DEFAULT_LEVEL)
            return v, v, False
        return 100, 100, False

    def _opts_with_traits(
        self,
        att: PetState,
        tgt: PetState,
        sk,
        *,
        acted_first: bool | None = None,
        dam_type: int | None = None,
    ) -> tuple[str, dict, trt.TraitEffect]:
        phys = self._is_physical(att, sk, dam_type=dam_type)
        atk_mod = self._buff_pct(att, "phyAtkPercent" if phys else "magAtkPercent")
        def_mod = self._buff_pct(tgt, "phyDefPercent" if phys else "magDefPercent")
        te = trt.eval_traits(
            att, tgt, sk, self.db,
            acted_first=acted_first,
            last_round_elements=self.last_round_elements,
            atk_mod_pct=atk_mod,
            def_mod_pct=def_mod,
        )
        if te.atk_mod_override is not None:
            atk_mod = te.atk_mod_override
        if te.def_mod_override is not None:
            def_mod = te.def_mod_override
        def_mod += te.def_mod_delta

        att_elem = te.att_element or te.move_element
        o: dict = {
            "attackerLevel": att.level or DEFAULT_LEVEL,
            "attackModifierPercent": atk_mod,
            "defenseModifierPercent": def_mod,
            "flatPowerBonus": self._buff_pct(att, "flatPowerBonus", move_element=att_elem) + te.flat_power_bonus,
        }
        if te.effective_power_pct:
            o["effectivePowerPercent"] = te.effective_power_pct
        pp = self._buff_pct(att, "powerPercent", move_element=att_elem) + te.power_pct_bonus
        tk_steps = self._buff_pct_steps(tgt, "damageTakenPercent", move_element=te.move_element)
        steps = [x for x in (pp, *tk_steps, *te.dmg_mult_percents) if x]
        if steps:
            o["damageMultiplierPercents"] = steps
        if te.def_indep_mult != 1.0:
            o["defenderIndependentMultiplier"] = te.def_indep_mult
        return te.move_element, o, te

    def _opts(self, att: PetState, tgt: PetState, sk) -> dict:
        _, o, _ = self._opts_with_traits(att, tgt, sk, acted_first=None)
        return o

    def _atk_def(self, att, tgt, sk, dam_type: int | None = None):
        phys = self._is_physical(att, sk, dam_type=dam_type)
        a = self._stat_value(att, "physicalAttack" if phys else "magicalAttack")
        d = self._stat_value(tgt, "physicalDefense" if phys else "magicalDefense")
        return a, d

    def _observed_acted_first(self, att_side: str) -> bool | None:
        if not self.casts:
            return None
        first_side = self.casts[0][0]
        return True if first_side == att_side else False

    _UNMODELED_BUFF_KEYWORDS = ("伤害", "威力", "物攻", "魔攻", "双攻", "物防", "魔防", "双防", "防御", "减伤", "增伤", "易伤", "克制", "暴击", "全属性")
    # 孤岛放逐 (200363) 仅用于界面展示层数的空基元镜像 Buff（实际乘区由 21080370/21080380 或特性计算）
    _DISPLAY_MIRROR_BUFF_IDS = frozenset({20520251, *range(20520253, 20520263)})

    def _has_unmodeled_combat_buff(self, ps: PetState) -> bool:
        """检查精灵是否带有未建模的战斗增减伤/属性 Buff（存在时跳过反推以免误收窄性格与个体）。"""
        for bid in ps.buffs:
            bid_i = int(bid)
            if bid_i in self._DISPLAY_MIRROR_BUFF_IDS:
                continue
            b = self.db.buffs.get(bid_i)
            if not b or b.get("mods"):
                continue
            desc = b.get("desc") or ""
            if desc and any(kw in desc for kw in self._UNMODELED_BUFF_KEYWORDS):
                return True
        return False

    def _narrow(
        self,
        att: PetState,
        tgt: PetState,
        sk,
        observed: int,
        *,
        dam_type: int | None = None,
        extra_dmg_taken_pct: float = 0.0,
    ) -> None:
        acted_first = self._observed_acted_first(att.side)
        move_elem, opts, te = self._opts_with_traits(att, tgt, sk, acted_first=acted_first, dam_type=dam_type)
        if extra_dmg_taken_pct:
            steps = list(opts.get("damageMultiplierPercents") or [])
            steps.append(float(extra_dmg_taken_pct))
            opts["damageMultiplierPercents"] = steps
        at = att.pet.trait_id if att.pet else 0
        dt = tgt.pet.trait_id if tgt.pet else 0
        # 依赖无法观测条件，或依赖先后手但本回合先后手未知，或免疫特性，或存在未建模战斗 Buff 时跳过反推
        if te.uncertain_for_narrow or te.def_indep_mult == 0.0:
            return
        if trt.is_order_dependent(at, dt) and acted_first is None:
            return
        if self._has_unmodeled_combat_buff(att) or self._has_unmodeled_combat_buff(tgt):
            return
        # 自适应技能若无协议 dam_type 且攻方双攻区间重叠，跳过反推以免误判物/魔防
        if sk.category == "adaptive" and dam_type not in (2, 3):
            p_lo, p_hi, _ = self._stat_value(att, "physicalAttack")
            m_lo, m_hi, _ = self._stat_value(att, "magicalAttack")
            if p_hi >= m_lo and m_hi >= p_lo:
                return
        eff = self.db.effectiveness(move_elem, self._pet_types(tgt))
        if eff < 1.0 and self._has_ignore_resist(att):
            eff = 1.0
        stab = move_elem in self._pet_types(att)
        phys = self._is_physical(att, sk, dam_type=dam_type)
        (alo, ahi, aexact), (dlo, dhi, dexact) = self._atk_def(att, tgt, sk, dam_type=dam_type)
        if att.side == "my" and tgt.side == "enemy" and aexact and not dexact:
            key = "physicalDefense" if phys else "magicalDefense"
            if tgt.estimator is not None:
                cands = tgt.estimator.possible_values(key)
                ok_vals = {d for d in cands if dmg.damage(alo, d, sk.power, eff, stab, opts)["min"] == observed}
                if ok_vals and tgt.estimator.observe_stat_values(key, ok_vals):
                    tgt.ranges = tgt.estimator.ranges()
                    nlo, nhi = tgt.ranges[key]
                    tgt.notes.append(f"{sk.name}{observed}→{'物防' if phys else '魔防'}{nlo}-{nhi}")
            else:
                r = dmg.narrow_defense(observed, alo, sk.power, eff, stab, opts, dlo, dhi)
                if r:
                    tgt.ranges[key] = [r[0], r[1]]
                    tgt.notes.append(f"{sk.name}{observed}→{'物防' if phys else '魔防'}{r[0]}-{r[1]}")
        elif att.side == "enemy" and tgt.side == "my" and dexact and not aexact:
            key = "physicalAttack" if phys else "magicalAttack"
            if att.estimator is not None:
                cands = att.estimator.possible_values(key)
                ok_vals = {a for a in cands if dmg.damage(a, dlo, sk.power, eff, stab, opts)["min"] == observed}
                if ok_vals and att.estimator.observe_stat_values(key, ok_vals):
                    att.ranges = att.estimator.ranges()
                    nlo, nhi = att.ranges[key]
                    att.notes.append(f"{sk.name}{observed}→{'物攻' if phys else '魔攻'}{nlo}-{nhi}")
            else:
                r = dmg.narrow_attack(observed, dlo, sk.power, eff, stab, opts, alo, ahi)
                if r:
                    att.ranges[key] = [r[0], r[1]]
                    att.notes.append(f"{sk.name}{observed}→{'物攻' if phys else '魔攻'}{r[0]}-{r[1]}")

    def _effective_speed(self, ps: PetState) -> tuple:
        lo, hi, ex = self._stat_value(ps, "speed")
        pct = self._buff_pct(ps, "speedPercent")
        flat = self._buff_pct(ps, "speedFlat")
        f = dmg.percent_factor(pct)
        return int(lo * f + flat), int(hi * f + flat)

    def _effective_priority(self, sk) -> int:
        """返回技能实际先手档位：迅捷（表内 priority=5）与沙暴下的扬尘（7080450）实际为先手+1（6）。"""
        if sk is None:
            return 0
        if sk.priority == 5 and "迅捷" in (sk.desc or ""):
            return 6
        if sk.id == 7080450 and self.weather_id == 6:  # 扬尘：天气为沙暴时先手+1
            return sk.priority + 1
        return sk.priority

    def _has_uncertain_speed_or_priority(self, ps: PetState) -> bool:
        """检查精灵是否带有迅捷/动态加速特性，或未建模的先手/速度类 Buff。"""
        if ps.pet and ps.pet.trait_id in trt.UNCERTAIN_SPEED_TRAITS:
            return True
        for bid in ps.buffs:
            b = self.db.buffs.get(int(bid))
            if not b:
                continue
            mods = b.get("mods") or {}
            if mods.get("priorityDelta"):
                return True
            desc = b.get("desc") or ""
            if "先手" in desc or "迅捷" in desc:
                return True
            if not mods and "速度" in desc:
                return True
        return False

    def _infer_speed(self) -> None:
        if len(self.casts) < 2 or getattr(self, "_speed_done_round", None) == self.round:
            return
        (s1, k1), (s2, k2) = self.casts[0], self.casts[1]
        if s1 == s2:
            return
        sk1, sk2 = self.db.get_skill(k1), self.db.get_skill(k2)
        p1, p2 = self._effective_priority(sk1), self._effective_priority(sk2)
        if not sk1 or not sk2 or p1 < 1 or p2 < 1 or p1 != p2:
            return
        me, en = self.active_pet("my"), self.active_pet("enemy")
        if not me or not en or "speed" in en.known:
            return
        if self._has_uncertain_speed_or_priority(me) or self._has_uncertain_speed_or_priority(en):
            return
        my_lo, my_hi = self._effective_speed(me)
        f = dmg.percent_factor(self._buff_pct(en, "speedPercent"))
        flat = self._buff_pct(en, "speedFlat")
        # 天气 18（霞光梦境）：速度慢的精灵先行动（不影响先手度）
        reversed_speed = (self.weather_id == 18)
        enemy_faster = (s1 == "enemy") != reversed_speed
        if en.estimator is not None:
            cands = en.estimator.possible_values("speed")
            if enemy_faster:
                ok_spds = {v for v in cands if int(v * f + flat) >= my_lo}
                note_txt = f"{'霞光梦境后手' if reversed_speed else '先手于我方'} → 速度≥{my_lo}"
            else:
                ok_spds = {v for v in cands if int(v * f + flat) <= my_hi}
                note_txt = f"{'霞光梦境先手' if reversed_speed else '后手于我方'} → 速度≤{my_hi}"
            if ok_spds and en.estimator.observe_stat_values("speed", ok_spds):
                en.ranges = en.estimator.ranges()
                en.notes.append(note_txt)
        else:
            lo, hi = en.ranges.get("speed", [0, 99999])
            if enemy_faster:
                lo = max(lo, math.ceil((my_lo - flat) / f))
                en.notes.append(f"{'霞光梦境后手' if reversed_speed else '先手于我方'} → 速度≥{my_lo}")
            else:
                hi = min(hi, math.floor((my_hi - flat) / f))
                en.notes.append(f"{'霞光梦境先手' if reversed_speed else '后手于我方'} → 速度≤{my_hi}")
            if lo <= hi:
                en.ranges["speed"] = [lo, hi]
        self._speed_done_round = self.round

    # ------------------------------------------------------------ 快照
    def _preview_acted_first(self, att: PetState, tgt: PetState, sk=None) -> bool | None:
        prio = self._effective_priority(sk)
        if sk is not None and 1 <= prio < 5:
            return False  # 后手-1/-2（如后发制人、风隐）
        a_lo, a_hi = self._effective_speed(att)
        t_lo, t_hi = self._effective_speed(tgt)
        reversed_speed = (self.weather_id == 18)
        if sk is not None and prio > 5:
            # 先手+1（含迅捷）：即使速度慢也有先手可能，保守按待定显示双分支
            certain_fast = (a_hi < t_lo) if reversed_speed else (a_lo > t_hi)
            return True if certain_fast else None
        if a_lo > t_hi:
            return False if reversed_speed else True
        if a_hi < t_lo:
            return True if reversed_speed else False
        return None

    _COUNTER_SPLIT_RE = re.compile(r"应对(?:状态|攻击|防御)[：:时]")
    _BASE_COMBO_RE = re.compile(r"(\d+)\s*连击")
    _COUNTER_COMBO_RE = re.compile(r"(?:变为|改为)\s*(\d+)\s*连击")
    _COUNTER_EXTRA_ATK_RE = re.compile(r"额外再攻击\s*(\d+)\s*次")
    _POISON_BASE_RE = re.compile(r"敌方每有1层中毒[^。]*威力\+(\d+)")
    _POISON_COUNTER_RE = re.compile(r"改为(?:本次)?(?:技能)?威力\+(\d+)")
    _COUNTER_PCT_RE = re.compile(r"本次(?:技能)?威力\+(\d+)\s*%")
    _COUNTER_FLAT_RE = re.compile(r"本次(?:技能)?威力\+(\d+)(?!\s*%)")
    _COUNTER_MULT_RE = re.compile(r"(?:本次(?:技能)?)?(?:威力|伤害)(翻倍|变为\s*([0-9.]+)\s*倍)")

    def _counter_pair(self, sk):
        """查找技能对应的「应对！xxx」变体技能；非基础技能或无配对时返回 None。"""
        if sk is None or sk.name.startswith("应对！"):
            return None
        sid = sk.id
        cand = self.db.get_skill(sid + 100 if 7_700_000 <= sid < 7_700_100 else sid + 1)
        if cand is not None and cand.name == f"应对！{sk.name}":
            return cand
        return None

    def _counter_spec(self, tgt: PetState, sk) -> dict | None:
        """解析应对攻击类技能的正常/应对双分支参数；无当回合伤害变化时返回 None。"""
        pair = self._counter_pair(sk)
        if pair is None:
            return None
        desc = sk.desc or ""
        if "应对" not in desc:
            return None
        parts = self._COUNTER_SPLIT_RE.split(desc, maxsplit=1)
        before = parts[0]
        after = parts[1] if len(parts) > 1 else ""

        self_dmg_normal = ("对自己造成" in before and "改为对敌方造成" in after)
        only_counter_attack = (before.strip() == "" and "造成" in after and pair.power > 0 and pair.category != "status")
        normal_no_enemy_dmg = (
            (sk.category == "status" and sk.power <= 0)
            or self_dmg_normal
            or only_counter_attack
        )
        normal_text = "对己" if self_dmg_normal else ("变化技能" if sk.category == "status" else "仅应对")
        ignore_resist = ("无视敌方系别抵抗" in after)

        m_bh = self._BASE_COMBO_RE.search(before)
        base_hits = int(m_bh.group(1)) if m_bh else 1
        counter_hits = base_hits
        if "连击数翻倍" in after:
            counter_hits = base_hits * 2
        elif (m_ch := self._COUNTER_COMBO_RE.search(after)):
            counter_hits = int(m_ch.group(1))
        elif (m_ea := self._COUNTER_EXTRA_ATK_RE.search(after)):
            counter_hits = base_hits + int(m_ea.group(1))

        counter_power = pair.power
        counter_cat = pair.category
        base_flat_bonus = 0.0
        counter_flat_bonus = 0.0
        counter_eff_pct = 0.0
        counter_atk_mult = 1.0

        # 未单独烘焙威力的应对技（如 友谊满溢 / 鸩毒 / 攻击增益翻倍）从应对条款解析当回合增量；
        # 严格排除「下次攻击」「下一次攻击」「威力永久」等非当回合增威效果
        if (
            pair.power == sk.power
            and sk.category != "status"
            and sk.power > 0
            and after
            and not any(k in after for k in ("下次攻击", "下一次攻击", "威力永久"))
        ):
            m_pb = self._POISON_BASE_RE.search(before)
            m_pc = self._POISON_COUNTER_RE.search(after)
            if m_pb and m_pc:
                poison_stk = sum(
                    max(1, int(n)) for bid, n in tgt.buffs.items()
                    if "中毒" in (self.db.buff_name(bid) or "")
                )
                if poison_stk > 0:
                    base_flat_bonus += float(m_pb.group(1)) * poison_stk
                    counter_flat_bonus += float(m_pc.group(1)) * poison_stk
            elif (m_pct := self._COUNTER_PCT_RE.search(after)):
                counter_eff_pct += float(m_pct.group(1))
            elif (m_flt := self._COUNTER_FLAT_RE.search(after)):
                counter_power = sk.power + int(m_flt.group(1))
            elif (m_mul := self._COUNTER_MULT_RE.search(after)):
                mult = 2.0 if m_mul.group(1) == "翻倍" else float(m_mul.group(2))
                counter_power = int(round(sk.power * mult))
            if any(k in after for k in ("攻击属性增益影响翻倍", "魔攻增益翻倍", "物攻增益翻倍")):
                counter_atk_mult = 2.0

        has_diff = (
            (normal_no_enemy_dmg and counter_power > 0 and counter_cat != "status")
            or counter_power != sk.power
            or counter_cat != sk.category
            or counter_hits != base_hits
            or counter_flat_bonus != base_flat_bonus
            or counter_eff_pct != 0.0
            or ignore_resist
            or counter_atk_mult != 1.0
        )
        if not has_diff or counter_power <= 0 or counter_cat == "status":
            return None
        return {
            "normal_no_enemy_dmg": normal_no_enemy_dmg,
            "normal_text": normal_text,
            "base_hits": base_hits,
            "counter_hits": counter_hits,
            "counter_power": counter_power,
            "counter_cat": counter_cat,
            "base_flat_bonus": base_flat_bonus,
            "counter_flat_bonus": counter_flat_bonus,
            "counter_eff_pct": counter_eff_pct,
            "ignore_resist": ignore_resist,
            "counter_atk_mult": counter_atk_mult,
        }

    def _eval_preview_range(
        self,
        att: PetState,
        tgt: PetState,
        sk,
        power: int,
        branches: list,
        *,
        dam_type: int | None = None,
        hits: int = 1,
        flat_bonus: float = 0.0,
        eff_pct_bonus: float = 0.0,
        ignore_resist: bool = False,
        atk_mod_mult: float = 1.0,
    ) -> tuple[int, int, float, bool, str, list[str]]:
        (alo, ahi, _), (dlo, dhi, _) = self._atk_def(att, tgt, sk, dam_type=dam_type)
        lo_all, hi_all = None, None
        final_eff, final_stab, final_elem = 1.0, False, sk.element
        tags: list[str] = []
        for af in branches:
            move_elem, opts, te = self._opts_with_traits(att, tgt, sk, acted_first=af, dam_type=dam_type)
            if hits > 1:
                opts["hitCount"] = hits
            if flat_bonus:
                opts["flatPowerBonus"] = float(opts.get("flatPowerBonus") or 0.0) + flat_bonus
            if eff_pct_bonus:
                opts["effectivePowerPercent"] = float(opts.get("effectivePowerPercent") or 0.0) + eff_pct_bonus
            if atk_mod_mult != 1.0 and float(opts.get("attackModifierPercent") or 0.0) > 0:
                opts["attackModifierPercent"] = float(opts["attackModifierPercent"]) * atk_mod_mult
            eff = self.db.effectiveness(move_elem, self._pet_types(tgt))
            if eff < 1.0 and (self._has_ignore_resist(att) or ignore_resist):
                eff = 1.0
            stab = move_elem in self._pet_types(att)
            a_lo = dmg.damage_range(alo, dlo, dhi, power, eff, stab, opts)
            a_hi = dmg.damage_range(ahi, dlo, dhi, power, eff, stab, opts)
            b_lo, b_hi = min(a_lo[0], a_hi[0]), max(a_lo[1], a_hi[1])
            lo_all = b_lo if lo_all is None else min(lo_all, b_lo)
            hi_all = b_hi if hi_all is None else max(hi_all, b_hi)
            final_eff, final_stab, final_elem = eff, stab, move_elem
            for t in te.tags:
                tag = (t + "?") if len(branches) > 1 else t
                if tag not in tags:
                    tags.append(tag)
        return lo_all or 0, hi_all or 0, final_eff, final_stab, final_elem, tags

    _POISON_REG_IDS = frozenset({20070010, 27020017, 27020038, 28810018})
    _POISON_MARK_IDS = frozenset({20070011, 20070012, 27020039, 27020040})
    _BURN_IDS = frozenset({20070020, 27020018})
    _LEECH_IDS = frozenset({20050010, 27020026})
    _STARFALL_IDS = frozenset({20940010, 20940011})
    _HEAL_EOR_IDS = frozenset({20170010, 20170030})
    _EFF_RES_50_IDS = frozenset({21660020, 21660090, 21660091})
    _EFF_RES_75_IDS = frozenset({21660100, 21660101})
    _EOR_RES_20_IDS = frozenset({20400310, 20400321})
    _ELECTRIC_IDS = frozenset({20011586})

    def _effect_resist_mult(self, ps: PetState) -> float:
        """返回效果抗性倍率（21660020/90/91 降 50%，21660100/01 降 75%）。"""
        for bid in ps.buffs:
            bi = int(bid)
            if bi in self._EFF_RES_75_IDS:
                return 0.25
        for bid in ps.buffs:
            bi = int(bid)
            if bi in self._EFF_RES_50_IDS:
                return 0.5
        return 1.0

    def _raw_dot_breakdown(self, ps: PetState, opp: PetState | None) -> tuple[list[dict], dict[str, int]]:
        """计算精灵在当前场上环境下的回合末各项 DoT 伤害（不考虑陨落屏蔽）。"""
        max_hp = ps.max_hp or 0
        if max_hp <= 0 or not ps.alive:
            return [], {"poison": 0, "burn": 0, "leech": 0, "curse": 0}
        types = self._pet_types(ps)
        t_self = ps.pet.trait_id if ps.pet else 0
        t_opp = opp.pet.trait_id if (opp and opp.pet) else 0
        round_mult = 2 if (t_self == 200095 or t_opp == 200095) else 1  # 双向光速
        poison_mult = round_mult + (1 if (t_self == 200186 or t_opp == 200186) else 0)  # 复方汤剂
        eff_res = self._effect_resist_mult(ps)
        eor_res = 0.8 if any(int(b) in self._EOR_RES_20_IDS for b in ps.buffs) else 1.0
        bids = {int(b) for b in ps.buffs}

        items: list[dict] = []
        totals = {"poison": 0, "burn": 0, "leech": 0, "curse": 0}

        # 1) 中毒 + 中毒印记（3% 最大生命 × 层数 × 毒系克制；普通中毒毒系免疫，中毒印记为场地印记不免疫）
        p_reg = sum(max(1, int(n)) for b, n in ps.buffs.items() if int(b) in self._POISON_REG_IDS)
        if "毒" in types or 20030011 in bids or 20030054 in bids:
            p_reg = 0
        p_mark = sum(max(1, int(n)) for b, n in ps.buffs.items() if int(b) in self._POISON_MARK_IDS)
        p_stk = p_reg + p_mark
        if p_stk > 0:
            p_eff = self.db.effectiveness("毒", types)
            p_dmg = math.floor(max_hp * 0.03 * p_stk * p_eff * eff_res * eor_res) * poison_mult
            if p_dmg > 0:
                totals["poison"] = p_dmg
                items.append({"kind": "poison", "label": "毒", "stacks": p_stk, "delta": -p_dmg,
                              "eff": p_eff, "mult": poison_mult})

        # 2) 灼烧（2% 最大生命 × 层数 × 火系克制；火系免疫；双向光速第二次结算按衰减/煤渣草增长后层数计算）
        b_stk = sum(max(1, int(n)) for b, n in ps.buffs.items() if int(b) in self._BURN_IDS)
        if "火" in types or 20030011 in bids or 20030031 in bids:
            b_stk = 0
        if b_stk > 0:
            b_eff = self.db.effectiveness("火", types)
            b1 = math.floor(max_hp * 0.02 * b_stk * b_eff * eff_res * eor_res)
            if round_mult == 2:
                if t_self == 200203 or t_opp == 200203:  # 煤渣草：衰减变为增长
                    b2_stk = b_stk + max(1, b_stk // 2)
                else:
                    b2_stk = b_stk - max(1, b_stk // 2) if b_stk > 1 else 0
                b_dmg = b1 + (math.floor(max_hp * 0.02 * b2_stk * b_eff * eff_res * eor_res) if b2_stk > 0 else 0)
            else:
                b_dmg = b1
            if b_dmg > 0:
                totals["burn"] = b_dmg
                items.append({"kind": "burn", "label": "烧", "stacks": b_stk, "delta": -b_dmg,
                              "eff": b_eff, "mult": round_mult})

        # 3) 寄生（2% 最大生命 × 层数，无系别克制，草系免疫，同时回复敌方等量生命）
        l_stk = sum(max(1, int(n)) for b, n in ps.buffs.items() if int(b) in self._LEECH_IDS)
        if "草" in types or bool(bids & {20030011, 20030041, 20030054, 20030340, 20030342}):
            l_stk = 0
        if l_stk > 0:
            l_dmg = math.floor(max_hp * 0.02 * l_stk * eff_res * eor_res) * round_mult
            if l_dmg > 0:
                totals["leech"] = l_dmg
                items.append({"kind": "leech", "label": "寄生", "stacks": l_stk, "delta": -l_dmg,
                              "mult": round_mult})

        # 4) 诅咒（15% 最大生命 × 恶系克制起）
        if 20070030 in bids:
            c_stk = max(1, int(ps.buffs[20070030]))
            c_eff = self.db.effectiveness("恶", types)
            c_dmg = math.floor(max_hp * 0.15 * c_stk * c_eff * eor_res) * round_mult
            if c_dmg > 0:
                totals["curse"] = c_dmg
                items.append({"kind": "curse", "label": "诅咒", "stacks": c_stk, "delta": -c_dmg,
                              "eff": c_eff, "mult": round_mult})
        return items, totals

    def _end_of_round_summary(self, ps: PetState | None, opp: PetState | None) -> dict | None:
        """汇总精灵回合结束预计扣血/回血（毒/烧/寄生/诅咒/再生/生长等）以及引电预警。"""
        if ps is None or not ps.alive or not ps.max_hp:
            return None
        max_hp = ps.max_hp
        cur_hp = ps.cur_hp or 0
        types = self._pet_types(ps)
        t_self = ps.pet.trait_id if ps.pet else 0
        t_opp = opp.pet.trait_id if (opp and opp.pet) else 0
        blocked = (t_self == 200241 or t_opp == 200241)  # 陨落：双方回合结束时的效果不触发
        round_mult = 2 if (t_self == 200095 or t_opp == 200095) else 1
        bids = {int(b) for b in ps.buffs}

        # 引电预警（叠满 2 层即刻触发 25% 最大生命 × 电系克制，不受陨落回合末屏蔽影响）
        electric = None
        e_stk = sum(max(1, int(n)) for b, n in ps.buffs.items() if int(b) in self._ELECTRIC_IDS)
        if e_stk > 0 and not bool(bids & {21660090, 21660100}):
            e_eff = self.db.effectiveness("电", types)
            e_res = self._effect_resist_mult(ps)
            e_burst = math.floor(max_hp * 0.25 * e_eff * e_res)
            if e_burst > 0:
                electric = {"stacks": e_stk, "burst": e_burst, "eff": e_eff}

        dot_items, _ = self._raw_dot_breakdown(ps, opp)
        heal_items: list[dict] = []
        h_stk = sum(max(1, int(n)) for b, n in ps.buffs.items() if int(b) in self._HEAL_EOR_IDS)
        if h_stk > 0:
            h_val = math.floor(max_hp * 0.05 * h_stk) * round_mult
            if h_val > 0:
                heal_items.append({"kind": "regen", "label": "回复", "stacks": h_stk, "delta": h_val})
        if t_self == 200087:  # 生长：回合结束回复 12% 生命
            g_val = math.floor(max_hp * 0.12) * round_mult
            if g_val > 0:
                heal_items.append({"kind": "growth", "label": "生长", "stacks": 1, "delta": g_val})
        if opp is not None and opp.alive and opp.max_hp:
            _, opp_dots = self._raw_dot_breakdown(opp, ps)
            if opp_dots["leech"] > 0:
                heal_items.append({"kind": "leech_heal", "label": "汲取", "stacks": 1, "delta": opp_dots["leech"]})
            if t_self in (200240, 280038) and opp_dots["poison"] > 0:  # 耐活王 / 月相
                heal_items.append({"kind": "poison_heal", "label": "毒回", "stacks": 1, "delta": opp_dots["poison"]})
            if t_self == 200152 and opp_dots["burn"] > 0:  # 仁心
                heal_items.append({"kind": "burn_heal", "label": "烧回", "stacks": 1, "delta": opp_dots["burn"]})

        all_items = dot_items + heal_items
        if blocked:
            if not all_items and not electric:
                return None
            return {
                "blocked": True, "reason": "陨落屏蔽", "items": [],
                "dot_total": 0, "heal_total": 0, "net": 0,
                "hp_after": cur_hp, "lethal": False, "electric": electric,
            }
        if not all_items and not electric:
            return None
        dot_total = sum(-it["delta"] for it in all_items if it["delta"] < 0)
        heal_total = sum(it["delta"] for it in all_items if it["delta"] > 0)
        net = heal_total - dot_total
        hp_after = max(0, min(max_hp, cur_hp + net))
        lethal = (dot_total > 0 and cur_hp > 0 and cur_hp + net <= 0)
        return {
            "blocked": False, "reason": "", "items": all_items,
            "dot_total": dot_total, "heal_total": heal_total, "net": net,
            "hp_after": hp_after, "lethal": lethal, "electric": electric,
        }

    def _starfall_stacks(self, att: PetState, tgt: PetState) -> int:
        """返回目标身上当前可被触发/计数的星陨印记层数（含 与星星同行 200217 转化全部印记）。"""
        if att.pet and att.pet.trait_id == 200217:
            return sum(max(1, int(n)) for b, n in tgt.buffs.items() if self._buff_scope(b) == "area")
        return sum(max(1, int(n)) for b, n in tgt.buffs.items() if int(b) in self._STARFALL_IDS)

    def _starfall_damage_range(
        self,
        att: PetState,
        tgt: PetState,
        sk,
        stacks: int,
        *,
        dam_type: int | None = None,
    ) -> tuple[int, int, float]:
        """按 BATTLE_GLOBAL_CONFIG.starfall=[1,24,-24] 计算星陨印记引爆的幻系伤害区间。"""
        sf_power = max(1, stacks * stacks + 24 * stacks - 24)
        phys = self._is_physical(att, sk, dam_type=dam_type)
        (alo, ahi, _), (dlo, dhi, _) = self._atk_def(att, tgt, sk, dam_type=dam_type)
        atk_mod = self._buff_pct(att, "phyAtkPercent" if phys else "magAtkPercent")
        def_mod = self._buff_pct(tgt, "phyDefPercent" if phys else "magDefPercent")
        at = att.pet.trait_id if att.pet else 0
        dt = tgt.pet.trait_id if tgt.pet else 0
        if at == 200276 and def_mod > 0:
            def_mod = 0.0
        elif at == 200343:
            def_mod = 0.0
        if dt == 200276 and atk_mod > 0:
            atk_mod = 0.0
        elif dt == 200343:
            atk_mod = 0.0
        sf_eff = self.db.effectiveness("幻", self._pet_types(tgt))
        if sf_eff < 1.0 and self._has_ignore_resist(att):
            sf_eff = 1.0
        opts: dict = {
            "attackerLevel": att.level or DEFAULT_LEVEL,
            "attackModifierPercent": atk_mod,
            "defenseModifierPercent": def_mod,
        }
        tk_steps = self._buff_pct_steps(tgt, "damageTakenPercent", move_element="幻")
        if tk_steps:
            opts["damageMultiplierPercents"] = tk_steps
        eff_res = self._effect_resist_mult(tgt)
        if eff_res != 1.0:
            opts["defenderIndependentMultiplier"] = eff_res
        r1 = dmg.damage_range(alo, dlo, dhi, sf_power, sf_eff, False, opts)
        r2 = dmg.damage_range(ahi, dlo, dhi, sf_power, sf_eff, False, opts)
        return min(r1[0], r2[0]), max(r1[1], r2[1]), sf_eff

    def _triggered_extra_damage(
        self,
        att: PetState,
        tgt: PetState,
        sk,
        direct_lo: int,
        direct_hi: int,
        move_elem: str,
        hp: int,
        *,
        dam_type: int | None = None,
    ) -> dict | None:
        """计算攻击技能触发的附带额外伤害（星陨印记引爆、重组追伤）。"""
        if direct_hi <= 0:
            return None  # 被完全免疫/无直伤的攻击不触发星陨引爆与重组追伤
        items: list[dict] = []
        ex_lo = ex_hi = 0
        # 1) 星陨印记：受到非幻系技能攻击时消耗层数并造成幻系额外伤害
        if move_elem != "幻":
            sf_stk = self._starfall_stacks(att, tgt)
            if sf_stk > 0:
                sf_lo, sf_hi, sf_eff = self._starfall_damage_range(att, tgt, sk, sf_stk, dam_type=dam_type)
                if sf_hi > 0:
                    ex_lo += sf_lo
                    ex_hi += sf_hi
                    items.append({"kind": "starfall", "label": "星陨", "short": "星",
                                  "stacks": sf_stk, "min": sf_lo, "max": sf_hi, "eff": sf_eff})
        # 2) 重组 (20642030 = +100% 幻系, 20642040 = +300% 幻系)
        if direct_hi > 0 and (20642040 in att.buffs or 20642030 in att.buffs):
            rc_mult = 3 if 20642040 in att.buffs else 1
            rc_eff = self.db.effectiveness("幻", self._pet_types(tgt))
            if rc_eff < 1.0 and self._has_ignore_resist(att):
                rc_eff = 1.0
            rc_lo = math.floor(direct_lo * rc_eff) * rc_mult
            rc_hi = math.floor(direct_hi * rc_eff) * rc_mult
            if rc_hi > 0:
                ex_lo += rc_lo
                ex_hi += rc_hi
                items.append({"kind": "reconstruct", "label": f"重组{rc_mult * 100}%", "short": "重",
                              "stacks": rc_mult, "min": rc_lo, "max": rc_hi, "eff": rc_eff})
        if not items or ex_hi <= 0:
            return None
        t_lo = direct_lo + ex_lo
        t_hi = direct_hi + ex_hi
        return {
            "min": ex_lo, "max": ex_hi, "items": items,
            "total_min": t_lo, "total_max": t_hi,
            "total_pct_min": round(100 * t_lo / tgt.max_hp, 1) if tgt.max_hp else None,
            "total_pct_max": round(100 * t_hi / tgt.max_hp, 1) if tgt.max_hp else None,
            "total_ko": "免疫" if t_hi == 0 else dmg.ko_label(t_lo, t_hi, hp),
        }

    @staticmethod
    def _attach_eor_ko(entry: dict, hp: int, tgt_eor_net: int) -> None:
        """若目标存在回合末净扣血（tgt_eor_net < 0），检查叠加后是否晋升斩杀线。"""
        if tgt_eor_net >= 0 or hp <= 0 or entry.get("min") is None or (entry.get("max") or 0) <= 0:
            return
        ex = entry.get("extra")
        lo = ex["total_min"] if ex else entry["min"]
        hi = ex["total_max"] if ex else entry["max"]
        base_ko = ex["total_ko"] if ex else entry.get("ko", "")
        if base_ko in ("必杀", "免疫"):
            return
        eff_hp = max(0, hp + tgt_eor_net)
        if lo >= eff_hp:
            entry["eor_ko"] = "含结算必杀"
        elif base_ko != "可能斩杀" and hi >= eff_hp:
            entry["eor_ko"] = "含结算可能杀"

    def _skill_preview(self, att: PetState, tgt: PetState, sid: int, *, tgt_eor_net: int = 0) -> dict:
        sk = self.db.get_skill(sid)
        if not sk:
            return {"id": sid, "name": str(sid)}
        out = {"id": sk.id, "name": sk.name, "element": sk.element, "category": sk.category, "cost": sk.cost,
               "power": sk.power, "text": "", "traits": []}
        is_shenglong_slash = sk.id in (7000399, 7000400) and int(getattr(att, "level_gained", 0) or 0) > 0
        # 引力偏转 (7190520)：应对攻击时以魔法伤害触发敌方星陨印记
        if sk.id == 7190520 and tgt:
            out["text"] = "变化技能"
            sf_stk = self._starfall_stacks(att, tgt)
            if sf_stk > 0:
                hp = (tgt.cur_hp or tgt.max_hp) + (tgt.shield or 0)
                sf_lo, sf_hi, sf_eff = self._starfall_damage_range(att, tgt, sk, sf_stk, dam_type=3)
                if sf_hi > 0:
                    ctr = {
                        "eff": sf_eff, "stab": False, "min": sf_lo, "max": sf_hi,
                        "pct_min": round(100 * sf_lo / tgt.max_hp, 1) if tgt.max_hp else None,
                        "pct_max": round(100 * sf_hi / tgt.max_hp, 1) if tgt.max_hp else None,
                        "ko": dmg.ko_label(sf_lo, sf_hi, hp),
                        "note": f"触发{sf_stk}层星陨",
                    }
                    self._attach_eor_ko(ctr, hp, tgt_eor_net)
                    out["counter"] = ctr
            return out

        spec = self._counter_spec(tgt, sk) if tgt else None
        if not tgt or (
            (sk.category == "status" or (sk.power <= 0 and not is_shenglong_slash))
            and not spec
        ):
            out["text"] = "变化技能" if sk.category == "status" else ""
            return out
        at = att.pet.trait_id if att.pet else 0
        dt = tgt.pet.trait_id if tgt.pet else 0
        acted_first = self._preview_acted_first(att, tgt, sk)
        # 若特性依赖先后手且当前速度待定，分别计算未触发/触发并取区间并集
        branches = [False, True] if (acted_first is None and trt.is_order_dependent(at, dt)) else [acted_first]
        hp = (tgt.cur_hp or tgt.max_hp) + (tgt.shield or 0)

        lo_all, hi_all, final_eff, final_elem = None, None, 1.0, sk.element
        if spec and spec["normal_no_enemy_dmg"]:
            out["text"] = spec["normal_text"]
        else:
            base_hits = spec["base_hits"] if spec else 1
            if sk.id == 7190260:  # 多维击打：1连击，敌方每有1层星陨印记连击数+1
                base_hits = 1 + self._starfall_stacks(att, tgt)
            base_flat = spec["base_flat_bonus"] if spec else 0.0
            lo_all, hi_all, final_eff, final_stab, final_elem, tags = self._eval_preview_range(
                att, tgt, sk, sk.power, branches, hits=base_hits, flat_bonus=base_flat
            )
            out["element"] = final_elem
            out["traits"] = tags
            out.update({"eff": final_eff, "stab": final_stab, "min": lo_all, "max": hi_all,
                        "pct_min": round(100 * lo_all / tgt.max_hp, 1) if tgt.max_hp else None,
                        "pct_max": round(100 * hi_all / tgt.max_hp, 1) if tgt.max_hp else None,
                        "ko": "免疫" if hi_all == 0 else dmg.ko_label(lo_all, hi_all, hp)})
            if base_hits > 1:
                out["hits"] = base_hits
            ex = self._triggered_extra_damage(att, tgt, sk, lo_all, hi_all, final_elem, hp)
            if ex:
                out["extra"] = ex
            self._attach_eor_ko(out, hp, tgt_eor_net)

        if spec:
            c_dam_type = None
            if spec["counter_cat"] != sk.category:
                c_dam_type = 2 if spec["counter_cat"] == "physical" else (3 if spec["counter_cat"] == "magical" else None)
            c_lo, c_hi, c_eff, c_stab, c_elem, c_tags = self._eval_preview_range(
                att, tgt, sk, spec["counter_power"], branches,
                dam_type=c_dam_type,
                hits=spec["counter_hits"],
                flat_bonus=spec["counter_flat_bonus"],
                eff_pct_bonus=spec["counter_eff_pct"],
                ignore_resist=spec["ignore_resist"],
                atk_mod_mult=spec["counter_atk_mult"],
            )
            if spec["normal_no_enemy_dmg"]:
                out["element"] = c_elem
                out["traits"] = c_tags
            if spec["normal_no_enemy_dmg"] or (c_lo, c_hi) != (lo_all, hi_all) or c_eff != final_eff:
                ctr = {
                    "eff": c_eff, "stab": c_stab, "min": c_lo, "max": c_hi,
                    "pct_min": round(100 * c_lo / tgt.max_hp, 1) if tgt.max_hp else None,
                    "pct_max": round(100 * c_hi / tgt.max_hp, 1) if tgt.max_hp else None,
                    "ko": "免疫" if c_hi == 0 else dmg.ko_label(c_lo, c_hi, hp),
                }
                if spec["counter_hits"] > 1:
                    ctr["hits"] = spec["counter_hits"]
                if spec["ignore_resist"]:
                    ctr["ignore_resist"] = True
                c_ex = self._triggered_extra_damage(att, tgt, sk, c_lo, c_hi, c_elem, hp, dam_type=c_dam_type)
                if c_ex:
                    ctr["extra"] = c_ex
                self._attach_eor_ko(ctr, hp, tgt_eor_net)
                out["counter"] = ctr
        return out

    def _pet_view(self, ps: PetState | None, idx: int, active: bool) -> dict | None:
        if ps is None:
            return None
        tr_sk = self.db.get_trait(ps.pet.trait_id) if ps.pet else None
        all_types = self._pet_types(ps)
        # 过滤掉游戏内部无名引擎 Buff（name 为空串的占位/检测 Buff 不上 HUD 展示）
        visible_buffs = []
        for b, n in ps.buffs.items():
            bname = (self.db.buff_name(b) or "").strip()
            if not bname:
                continue
            visible_buffs.append({"id": b, "name": bname, "n": n, "scope": self._buff_scope(b)})
        nature_tag, nature_tip = ("", "")
        if ps.estimator is not None:
            nature_tag, nature_tip = ps.estimator.summary()
        v = {"idx": idx, "name": ps.name, "pet_id": ps.pet_id, "types": list(all_types), "level": ps.level,
             "hp": ps.cur_hp, "max_hp": ps.max_hp, "shield": ps.shield, "energy": ps.energy, "alive": ps.alive, "active": active,
             "buffs": visible_buffs,
             "trait_name": tr_sk.name if tr_sk else "",
             "trait_desc": tr_sk.desc if tr_sk else "",
             "hp_hint": ps.hp_hint, "nature_tag": nature_tag, "nature_tip": nature_tip,
             "notes": ps.notes[-3:], "skills": list(ps.skills)}
        if ps.pet or all_types:
            v["weak"] = [(e, m) for e, m in self.db.weaknesses(all_types)][:5]
        return v

    def snapshot(self) -> dict:
        with self.lock:
            me, en = self.active_pet("my"), self.active_pet("enemy")
            my_eor = self._end_of_round_summary(me, en)
            en_eor = self._end_of_round_summary(en, me)
            snap = {
                "round": self.round, "weather": self.weather, "phase": self.phase, "last": self.last_event,
                "log": list(self.log[-6:]), "version": self.version,
                "my_team": [self._pet_view(p, i, i == self.active["my"]) for i, p in enumerate(self.team["my"])],
                "enemy_team": [self._pet_view(p, i, i == self.active["enemy"]) for i, p in enumerate(self.team["enemy"])],
                "my": self._pet_view(me, self.active["my"], True) if me else None,
                "enemy": self._pet_view(en, self.active["enemy"], True) if en else None,
                "my_eor": my_eor, "enemy_eor": en_eor,
                "my_skills": [], "enemy_slots": [], "enemy_stats": {}, "speed": None, "threats": [],
            }
            my_eor_net = my_eor["net"] if (my_eor and not my_eor.get("blocked")) else 0
            en_eor_net = en_eor["net"] if (en_eor and not en_eor.get("blocked")) else 0
            if me and en:
                snap["my_skills"] = [self._skill_preview(me, en, sid, tgt_eor_net=en_eor_net) for sid in me.skills]
                snap["speed"] = self._speed_verdict(me, en)
            if en:
                snap["enemy_slots"] = self._enemy_slots(en, me, tgt_eor_net=my_eor_net)
                snap["enemy_stats"] = {k: self._stat_value(en, k)[:2] for k in STATS if k != "hp"}
            if me and en:
                snap["threats"] = self._threats(en, me, tgt_eor_net=my_eor_net)
            return snap

    def _enemy_slots(self, en: PetState, me: PetState | None = None, *, tgt_eor_net: int = 0) -> list:
        slots = []
        for sid in en.skills:
            sk = self.db.get_skill(sid)
            item = {"id": sid, "name": sk.name if sk else str(sid), "element": sk.element if sk else "",
                    "revealed": True}
            if me is not None:
                item["preview"] = self._skill_preview(en, me, sid, tgt_eor_net=tgt_eor_net)
            slots.append(item)
        return slots

    def _speed_verdict(self, me: PetState, en: PetState) -> dict:
        m_lo, m_hi = self._effective_speed(me)
        e_lo, e_hi = self._effective_speed(en)
        if m_lo > e_hi:
            verdict = "我方先手"
        elif m_hi < e_lo:
            verdict = "敌方先手"
        else:
            verdict = "速度待定"
        return {"my": [m_lo, m_hi], "enemy": [e_lo, e_hi], "verdict": verdict}

    @staticmethod
    def _peak_damage(p: dict) -> int:
        ex = p.get("extra")
        base_hi = ex["total_max"] if ex else (p.get("max") or 0)
        ctr = p.get("counter") or {}
        c_ex = ctr.get("extra")
        ctr_hi = c_ex["total_max"] if c_ex else (ctr.get("max") or 0)
        return max(base_hi, ctr_hi)

    def _threats(self, en: PetState, me: PetState, *, tgt_eor_net: int = 0) -> list:
        out = []
        for slot in self._enemy_slots(en):
            p = self._skill_preview(en, me, slot["id"], tgt_eor_net=tgt_eor_net)
            ctr = p.get("counter")
            if p.get("max") is not None or (ctr and ctr.get("max") is not None):
                p["revealed"] = True
                out.append(p)
        out.sort(key=lambda x: -self._peak_damage(x))
        return out[:2]
