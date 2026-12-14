"""离线演示：用真实数据库中的精灵/技能和一套「隐藏真实面板」生成一场完整对局的事件流。

对手的隐藏面板只用来生成伤害/先后手事件；BattleTracker 看不到，需自己由事件收窄——
因此演示同时是推算引擎的自检。
"""
from __future__ import annotations

from core import damage as dmg
from core import stats as st
from core.constants import nature_multiplier
from core.database import RocoDatabase

# (精灵名, 性格id, 每项个体点数) — 6v6 完整演示阵容
MY_TEAM = [
    ("火神", "cheerful", 60), ("影狸", "timid", 60), ("翠顶夫人", "bold", 60),
    ("迪莫", "smart", 60), ("恶魔狼", "adamant", 60), ("遁地鼠", "brave", 60),
]
ENEMY_TEAM = [
    ("岚鸟", "adamant", 60), ("燃薪虫", "brave", 60), ("千棘盔", "calm", 60),
    ("叮叮恶魔", "cheerful", 60), ("焰火", "timid", 60), ("喵喵", "grounded", 60),
]


def _true_stats(pet, nature, iv):
    return {k: st.calc_stat(k, pet.race[k], iv, nature_multiplier(nature, k)) for k in pet.race}


def _damaging(db: RocoDatabase, pet, n=4):
    ids = []
    for sid, _name, _pct in db.pet_usage(pet.id)["skills"]:
        sk = db.get_skill(sid)
        if sk and sk.category in ("physical", "magical") and sk.power > 0 and sid not in ids:
            ids.append(sid)
    for sid in pet.skill_pool:  # 不足时用学习池补
        sk = db.get_skill(sid)
        if len(ids) >= n:
            break
        if sk and sk.category in ("physical", "magical") and sk.power > 0 and sid not in ids:
            ids.append(sid)
    return ids[:n]


class DemoBattle:
    def __init__(self, db: RocoDatabase):
        self.db = db
        self.my = [self._mk(n, nat, iv) for n, nat, iv in MY_TEAM]
        self.en = [self._mk(n, nat, iv) for n, nat, iv in ENEMY_TEAM]
        self.steps = self._script()
        self.pos = 0

    def _mk(self, name, nature, iv):
        pet = self.db.find_pet(name)
        stats = _true_stats(pet, nature, iv)
        return {"pet": pet, "stats": stats, "hp": stats["hp"], "skills": _damaging(self.db, pet),
                "creature": {"pet_id": pet.id, "name": pet.name, "level": 60, "types": list(pet.types),
                             "max_hp": stats["hp"], "current_hp": stats["hp"],
                             "stats": [stats[k] for k in ("hp", "physicalAttack", "magicalAttack", "physicalDefense", "magicalDefense", "speed")]}}

    # 协议里对手的战斗面板不明文给出 → 演示中敌方不带 stats，只带 max_hp
    def _enter_event(self):
        my = [{**m["creature"], "skills": m["skills"], "energy": 10} for m in self.my]
        en = []
        for e in self.en:
            c = dict(e["creature"])
            c.pop("stats", None)
            en.append(c)
        return {"kind": "battle_enter", "my": my, "enemy": en, "round": 1}

    def _hit(self, att, tgt, sid, att_side):
        sk = self.db.get_skill(sid)
        phys = sk.category == "physical"
        a = att["stats"]["physicalAttack" if phys else "magicalAttack"]
        d = tgt["stats"]["physicalDefense" if phys else "magicalDefense"]
        eff = self.db.effectiveness(sk.element, tgt["pet"].types)
        stab = sk.element in att["pet"].types
        v = dmg.damage(a, d, sk.power, eff, stab, {"attackerLevel": 60})["min"]
        tgt["hp"] = max(0, tgt["hp"] - v)
        tside = "enemy" if att_side == "my" else "my"
        evs = [{"kind": "skill_cast", "side": att_side, "skill_id": sid, "energy_after": 8},
               {"kind": "damage", "target_side": tside, "damage": v, "hp_after": tgt["hp"], "skill_id": sid}]
        if tgt["hp"] <= 0:
            evs.append({"kind": "defeat", "side": tside})
        return evs

    def _script(self):
        steps = [[self._enter_event()]]
        mi = ei = 0
        rnd = 0
        while mi < len(self.my) and ei < len(self.en) and rnd < 60:
            rnd += 1
            me, en = self.my[mi], self.en[ei]
            evs = [{"kind": "round_start", "round": rnd}]
            my_sid = me["skills"][(rnd - 1) % len(me["skills"])]
            en_sid = en["skills"][(rnd - 1) % len(en["skills"])]
            order = ["my", "enemy"] if me["stats"]["speed"] >= en["stats"]["speed"] else ["enemy", "my"]
            for side in order:
                att, tgt = (me, en) if side == "my" else (en, me)
                if att["hp"] <= 0 or tgt["hp"] <= 0:
                    continue
                evs += self._hit(att, tgt, my_sid if side == "my" else en_sid, side)
            steps.append(evs)
            if en["hp"] <= 0:
                ei += 1
                if ei < len(self.en):
                    steps.append([{"kind": "switch", "side": "enemy", "slot": ei}])
            if me["hp"] <= 0:
                mi += 1
                if mi < len(self.my):
                    steps.append([{"kind": "switch", "side": "my", "slot": mi}])
        steps.append([{"kind": "battle_finish", "result": "WIN" if ei >= len(self.en) else "LOSE"}])
        return steps

    def has_next(self) -> bool:
        return self.pos < len(self.steps)

    def next_step(self):
        if not self.has_next():
            return []
        evs = self.steps[self.pos]
        self.pos += 1
        return evs

    def reset(self):
        self.pos = 0
