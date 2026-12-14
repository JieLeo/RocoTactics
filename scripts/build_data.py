"""构建精简数据库 data/roco_lite.sqlite。

用法（仅在需要重新从原始数据包构建时使用，项目已自带构建好的 data/roco_lite.sqlite）：
  python scripts/build_data.py --auth-dir <native-data目录> --rock-json <runtime.json路径>
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.constants import ELEMENT_BY_ID  # noqa: E402

OUT = ROOT / "data" / "roco_lite.sqlite"

SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE pets(id INTEGER PRIMARY KEY, name TEXT, types TEXT, hp INT, patk INT, matk INT, pdef INT, mdef INT, spd INT,
                  max_energy INT, trait_id INT, skill_pool TEXT);
CREATE TABLE skills(id INTEGER PRIMARY KEY, name TEXT, element TEXT, category TEXT, power INT, cost INT, priority INT, desc TEXT);
CREATE TABLE buffs(id INTEGER PRIMARY KEY, name TEXT, desc TEXT, mods TEXT, clean_on_rest INTEGER NOT NULL DEFAULT 1, is_area INTEGER NOT NULL DEFAULT 0);
CREATE TABLE type_chart(atk TEXT, def TEXT, mult REAL, PRIMARY KEY(atk, def));
CREATE TABLE pvp_usage(pet_id INTEGER PRIMARY KEY, natures TEXT, skills TEXT);
CREATE INDEX pets_name ON pets(name);
CREATE INDEX skills_name ON skills(name);
"""


def load(p: Path):
    with open(p, "r", encoding="utf-8") as f:
        return json.load(f)


def strip_tags(s: str) -> str:
    import re
    return re.sub(r"<[^>]+>", "", s or "")


def main() -> None:
    ap = argparse.ArgumentParser(description="从原始游戏数据表重建 data/roco_lite.sqlite")
    ap.add_argument("--auth-dir", required=True, help="包含 authority/、roco_buff_calc_map.json、pokedex_800_pvp_usage_v340.json 的目录")
    ap.add_argument("--rock-json", required=True, help="包含 18x18 typeChart 与技能校对的 runtime.json 路径")
    args = ap.parse_args()
    auth_dir = Path(args.auth_dir)
    rock_json = Path(args.rock_json)

    petbase = load(auth_dir / "authority" / "petbase.json")
    skill = load(auth_dir / "authority" / "skill.json")
    level_skill = load(auth_dir / "authority" / "level_skill.json")
    buff = load(auth_dir / "authority" / "buff.json")
    buff_map = load(auth_dir / "roco_buff_calc_map.json")
    usage = load(auth_dir / "pokedex_800_pvp_usage_v340.json")["pets"]
    rock = load(rock_json)

    rock_skill = {}
    for s in rock["skills"]:
        rock_skill.setdefault(s["name"], s)

    if OUT.exists():
        OUT.unlink()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(OUT)
    db.executescript(SCHEMA)

    # type chart
    chart = rock["typeChart"]
    types = chart["types"]
    rows = []
    for i, a in enumerate(types):
        for j, d in enumerate(types):
            rows.append((a, d, float(chart["matrix"][i][j])))
    db.executemany("INSERT INTO type_chart VALUES(?,?,?)", rows)

    # pets
    pets = []
    for pid, p in petbase.items():
        if not p.get("hp_max_race"):
            continue
        tys = [ELEMENT_BY_ID.get(t) for t in (p.get("unit_type") or [])]
        tys = [t for t in tys if t]
        pool = [x["param"] for x in (level_skill.get(str(p.get("level_skill_conf_id")), {}) or {}).get("level", [])]
        pets.append((int(pid), p["name"], ",".join(tys), p["hp_max_race"], p["phy_attack_race"], p["spe_attack_race"],
                     p["phy_defence_race"], p["spe_defence_race"], p["speed_race"], p.get("max_energy") or 10,
                     p.get("pet_feature") or 0, ",".join(str(x) for x in pool)))
    db.executemany("INSERT INTO pets VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", pets)

    # skills
    skills = []
    for sid, s in skill.items():
        name = s.get("name") or ""
        dam = s.get("dam_para") or [0]
        power = int(dam[0]) if dam and isinstance(dam[0], (int, float)) and dam[0] <= 1000 else 0
        dtype = s.get("damage_type")
        cat = {2: "physical", 3: "magical", 4: "adaptive"}.get(dtype, "status")
        if power == 0 and cat != "status":
            cat = "status"
        elem = ELEMENT_BY_ID.get(s.get("skill_dam_type"))
        r = rock_skill.get(name)
        if r:
            elem = r["type"] or elem
            cat = r["category"] if r["category"] in ("physical", "magical", "status") else cat
            if r.get("basePower"):
                power = int(r["basePower"])
        cost = (s.get("energy_cost") or [0])[0]
        skills.append((int(sid), name, elem or "普通", cat, power, int(cost or 0), s.get("skill_priority") or 0,
                       strip_tags(s.get("desc") or "")))
    db.executemany("INSERT INTO skills VALUES(?,?,?,?,?,?,?,?)", skills)

    # buffs
    from core.updater import classify_buff_flags
    rows = []
    for bid, b in buff.items():
        mods = {k: v for k, v in (buff_map.get(bid) or {}).items() if k not in ("id", "name", "desc", "typeId", "baseIds")}
        bname = b.get("name") or ""
        bdesc = strip_tags(b.get("desc") or "")
        clean_rest, is_area = classify_buff_flags(b, name=bname, desc=bdesc, mods=mods)
        rows.append((int(bid), bname, bdesc, json.dumps(mods, ensure_ascii=False), clean_rest, is_area))
    db.executemany("INSERT INTO buffs VALUES(?,?,?,?,?,?)", rows)
    n_buffs = len(rows)

    # usage
    rows = []
    for pid, u in usage.items():
        if u.get("data_status") != "ok":
            continue
        nat = [(x["name"], x["percent"]) for x in (u.get("nature_usage") or [])[:5]]
        sk = [(x["id"], x["name"], x["percent"]) for x in (u.get("skill_usage") or [])[:8]]
        rows.append((int(pid), json.dumps(nat, ensure_ascii=False), json.dumps(sk, ensure_ascii=False)))
    db.executemany("INSERT INTO pvp_usage VALUES(?,?,?)", rows)
    n_usage = len(rows)

    db.execute("INSERT INTO meta VALUES('rules', ?)", (rock["meta"].get("rulesVersion", ""),))
    db.commit()
    db.execute("VACUUM")
    db.close()
    print(f"OK {OUT} {OUT.stat().st_size/1024:.0f} KB pets={len(pets)} skills={len(skills)} buffs={n_buffs} usage={n_usage}")


if __name__ == "__main__":
    main()
