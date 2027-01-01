"""只读数据库加载（启动时一次性载入内存字典）。"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from . import paths

DB_PATH = paths.db_path()


@dataclass(frozen=True)
class Pet:
    id: int
    name: str
    types: tuple
    race: dict  # hp, physicalAttack, magicalAttack, physicalDefense, magicalDefense, speed
    max_energy: int = 10
    trait_id: int = 0
    skill_pool: tuple = ()
    form: str = ""


@dataclass(frozen=True)
class Skill:
    id: int
    name: str
    element: str
    category: str  # physical / magical / status
    power: int
    cost: int
    priority: int
    desc: str = ""


class RocoDatabase:
    def __init__(self, path: Path | str = DB_PATH):
        self.path = Path(path)
        self.reload()

    def reload(self) -> None:
        db = sqlite3.connect(str(self.path))
        self.pets: dict[int, Pet] = {}
        self.pets_by_name: dict[str, list[Pet]] = {}
        pcols = {r[1] for r in db.execute("PRAGMA table_info(pets)")}
        if "form" in pcols:
            pet_sql = "SELECT id,name,types,hp,patk,matk,pdef,mdef,spd,max_energy,trait_id,skill_pool,form FROM pets"
        else:
            pet_sql = "SELECT id,name,types,hp,patk,matk,pdef,mdef,spd,max_energy,trait_id,skill_pool,'' FROM pets"
        for r in db.execute(pet_sql):
            pet = Pet(r[0], r[1], tuple(t for t in r[2].split(",") if t),
                      {"hp": r[3], "physicalAttack": r[4], "magicalAttack": r[5], "physicalDefense": r[6],
                       "magicalDefense": r[7], "speed": r[8]}, r[9], r[10],
                      tuple(int(x) for x in r[11].split(",") if x), r[12] or "")
            self.pets[pet.id] = pet
            self.pets_by_name.setdefault(pet.name, []).append(pet)
        self.skills: dict[int, Skill] = {}
        self.skills_by_name: dict[str, list[Skill]] = {}
        for r in db.execute("SELECT id,name,element,category,power,cost,priority,desc FROM skills"):
            sid, name, elem, cat, power, cost, prio, desc = r
            if cat == "status" and power > 0 and ("更高的一项" in desc or "自适应" in desc):
                cat = "adaptive"
            elif sid in (7000399, 7000400) and cat == "status":
                cat = "physical"  # 圣龙斩：表内基础威力 0、实际威力 = 局内提升等级 * 20
            sk = Skill(sid, name, elem, cat, power, cost, prio, desc)
            self.skills[sk.id] = sk
            self.skills_by_name.setdefault(sk.name, []).append(sk)
        self.buffs: dict[int, dict] = {}
        bcols = {r[1] for r in db.execute("PRAGMA table_info(buffs)")}
        if "clean_on_rest" in bcols and "is_area" in bcols:
            for r in db.execute("SELECT id,name,desc,mods,clean_on_rest,is_area FROM buffs"):
                self.buffs[r[0]] = {
                    "id": r[0], "name": r[1], "desc": r[2], "mods": json.loads(r[3] or "{}"),
                    "clean_on_rest": bool(r[4]), "is_area": bool(r[5]),
                }
        else:
            for r in db.execute("SELECT id,name,desc,mods FROM buffs"):
                self.buffs[r[0]] = {
                    "id": r[0], "name": r[1], "desc": r[2], "mods": json.loads(r[3] or "{}"),
                    "clean_on_rest": True, "is_area": False,
                }
        self.chart: dict[tuple, float] = {(a, d): m for a, d, m in db.execute("SELECT atk,def,mult FROM type_chart")}
        db.close()

    # ---- 查询 ----
    def get_pet(self, pet_id) -> Pet | None:
        if pet_id is None:
            return None
        pet_id = int(pet_id)
        p = self.pets.get(pet_id)
        if p is None and pet_id >= 900000000:  # 异色
            p = self.pets.get(pet_id % 900000000)
        return p

    @staticmethod
    def is_playable_pet(pet: Pet) -> bool:
        """是否为常规可出战 PvP 精灵（排除废弃、PvE 首领 8xxx、记忆 9xxx 及高 ID 剧情/自走棋占位副本）。"""
        if pet.id >= 6000:
            return False
        nm = pet.name or ""
        if not nm or any(bad in nm for bad in ("已废弃", "测试", "模板", "占位", "？？？")):
            return False
        return True

    def find_pet(self, name: str) -> Pet | None:
        lst = self.pets_by_name.get(name)
        if not lst:
            return None
        for p in lst:
            if self.is_playable_pet(p):
                return p
        for p in lst:
            if "已废弃" not in p.name:
                return p
        return lst[0]

    def search_pets(self, text: str, limit: int = 30) -> list[Pet]:
        """搜索可出战 PvP 精灵；同名不同形态/属性（如「本来的样子」与「永生的样子」）一并列出。"""
        text = text.strip()
        out: list[Pet] = []
        seen: set[tuple] = set()
        for p in self.pets.values():
            if not self.is_playable_pet(p):
                continue
            if text and text not in p.name and text not in p.form:
                continue
            sig = (p.name, p.types, p.form, tuple(p.race.values()))
            if sig in seen:
                continue
            seen.add(sig)
            out.append(p)
            if len(out) >= limit:
                break
        return out

    def get_skill(self, skill_id) -> Skill | None:
        if skill_id is None:
            return None
        sid = int(skill_id)
        if sid not in self.skills and sid >= 10_000_000 and sid % 100 == 0:
            sid //= 100
        return self.skills.get(sid)

    def get_trait(self, trait_id) -> Skill | None:
        if not trait_id:
            return None
        return self.skills.get(int(trait_id))

    def find_skill(self, name: str) -> Skill | None:
        lst = self.skills_by_name.get(name)
        return lst[0] if lst else None

    def effectiveness(self, move_type: str, defender_types) -> float:
        m = 1.0
        for t in defender_types:
            m *= self.chart.get((move_type, t), 1.0)
        return m

    def weaknesses(self, defender_types) -> list[tuple[str, float]]:
        from .constants import ELEMENTS
        res = [(e, self.effectiveness(e, defender_types)) for e in ELEMENTS]
        return sorted([x for x in res if x[1] > 1.0], key=lambda x: -x[1])

    def buff_mods(self, buff_id) -> dict:
        b = self.buffs.get(int(buff_id)) if buff_id is not None else None
        return b["mods"] if b else {}

    def buff_name(self, buff_id) -> str:
        b = self.buffs.get(int(buff_id)) if buff_id is not None else None
        return b["name"] if b else str(buff_id)

    def buff_scope(self, buff_id) -> str:
        """返回 Buff 生命周期类别：'area'（场地印记）| 'persist'（随宠持久，如冻结）| 'temp'（离场清除）。"""
        b = self.buffs.get(int(buff_id)) if buff_id is not None else None
        if not b:
            return "temp"
        if b.get("is_area"):
            return "area"
        return "temp" if b.get("clean_on_rest", True) else "persist"
