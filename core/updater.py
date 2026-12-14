"""数据更新模块：支持本地 Pak 一键解包同步、已解包目录/JSON 导入，以及在线刷新 PvP 热门配招。"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import msgpack

from . import bin_decoder, paths
from .constants import ELEMENT_BY_ID
from .database import DB_PATH

DEFAULT_USAGE_API = "https://wegame.shallow.ink/api/v1/games/rocom/ingame/pet/stat"
DEFAULT_AES_KEY = "0x34254D23E47299B3B7F6C4CFDE9BD0688703446D9D8F37B2EBDDDE5B06ED5ADF"
CONFIG_PATH = paths.config_path()

# 从游戏 Pak 提取的最小必需目录（仅数据表与协议描述符，秒级完成）
PAK_DEFAULT_FILTERS = (
    "NRC/Content/ScriptC/Data/Bin/",
    "NRC/Content/ScriptC/Data/PB/",
)

# 同步 roco_lite.sqlite 与 rkpp_data.sqlite 所需的全部 Bin 表
CORE_BIN_TABLES = ("PETBASE_CONF", "SKILL_CONF", "LEVEL_SKILL_CONF", "BUFF_CONF", "BUFFBASE_CONF")
RKPP_EXTRA_TABLES = (
    "ATTRIBUTE_CONF",
    "MONSTER_CONF",
    "MONSTER_SKILLBANK_CONF",
    "PET_CONF",
    "PET_INFO_CONF",
    "SPECIAL_MOVE_CONF",
)

# FieldDescriptorProto.Type -> (类型名, wire_type)
_PB_TYPE_INFO = {
    1: ("double", 1),
    2: ("float", 5),
    3: ("int64", 0),
    4: ("uint64", 0),
    5: ("int32", 0),
    6: ("fixed64", 1),
    7: ("fixed32", 5),
    8: ("bool", 0),
    9: ("string", 2),
    10: ("group", 3),
    11: ("message", 2),
    12: ("bytes", 2),
    13: ("uint32", 0),
    14: ("enum", 0),
    15: ("sfixed32", 5),
    16: ("sfixed64", 1),
    17: ("sint32", 0),
    18: ("sint64", 0),
}

# BUFFBASE_CONF.buffbase_param[0].params[0] 对应的属性增益/减益键
_BUFFBASE_ATTR_PCT = {
    29: ("phyAtkPercent", 1.0),
    30: ("magAtkPercent", 1.0),
    31: ("phyDefPercent", 1.0),
    32: ("magDefPercent", 1.0),
    33: ("phyAtkPercent", -1.0),
    34: ("magAtkPercent", -1.0),
    35: ("phyDefPercent", -1.0),
    36: ("magDefPercent", -1.0),
}


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _strip_tags(s: str) -> str:
    return re.sub(r"<[^>]+>", "", s or "")


def _clean_num(val: float) -> int | float:
    r = round(val, 4)
    return int(r) if float(r).is_integer() else r


def load_update_config(cfg_path: Path | str | None = None) -> dict:
    p = Path(cfg_path) if cfg_path else paths.config_path()
    defaults = {
        "paks_path": "",
        "aes_key": "",
        "sync_usage": False,
        "endpoint": DEFAULT_USAGE_API,
        "token": "",
        "team_type": 2,
    }
    if p.exists():
        try:
            loaded = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                defaults.update(loaded)
        except Exception:
            pass
    return defaults


def save_update_config(cfg: dict, cfg_path: Path | str | None = None) -> None:
    p = Path(cfg_path) if cfg_path else paths.config_path()
    merged = load_update_config(p)
    merged.update(cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")


def db_summary(db_path: Path | str | None = None) -> dict:
    target = Path(db_path) if db_path else paths.db_path()
    db = sqlite3.connect(str(target), timeout=15.0)
    try:
        counts = {
            t: db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ("pets", "skills", "buffs", "pvp_usage")
        }
        meta = dict(db.execute("SELECT key, value FROM meta").fetchall())
    finally:
        db.close()
    return {**counts, "meta": meta}


def resolve_paks_path(raw_path: Path | str) -> Path:
    """智能解析用户填写的本地 Pak 路径。

    支持：
    - 直接填写 `...\\Win64\\NRC\\Content\\Paks` 目录
    - 填写游戏安装根目录（自动定位 `Win64/NRC/Content/Paks` 或子级 `Paks`）
    - 直接填写单个 `.pak` 文件（取其所在目录）
    - 填写安卓 `.apk` 安装包
    """
    text = str(raw_path or "").strip().strip('"').strip("'")
    if not text:
        raise ValueError("请先填写本地游戏 Paks 目录或 .apk 文件路径")
    p = Path(text).expanduser()
    if not p.exists():
        raise FileNotFoundError(f"路径不存在：{p}")

    if p.is_file():
        suf = p.suffix.lower()
        if suf == ".apk":
            return p.resolve()
        if suf in (".pak", ".utoc"):
            return p.parent.resolve()
        raise ValueError(f"不支持的文件类型：{p.name}（请选择 Paks 目录、.pak 或 .apk 文件）")

    def _has_paks(d: Path) -> bool:
        try:
            return any(d.glob("*.pak")) or any(d.glob("*.utoc"))
        except OSError:
            return False

    if _has_paks(p):
        return p.resolve()

    common_rel = (
        Path("Paks"),
        Path("Content") / "Paks",
        Path("NRC") / "Content" / "Paks",
        Path("Win64") / "NRC" / "Content" / "Paks",
        Path("Game") / "Win64" / "NRC" / "Content" / "Paks",
        Path("Client") / "Win64" / "NRC" / "Content" / "Paks",
    )
    for rel in common_rel:
        cand = p / rel
        if cand.is_dir() and _has_paks(cand):
            return cand.resolve()

    # 浅层搜索名为 Paks 的子目录（最多 4 层）
    for root, dirs, files in os.walk(p):
        cur = Path(root)
        depth = len(cur.relative_to(p).parts)
        if depth > 4:
            dirs[:] = []
            continue
        if any(f.lower().endswith((".pak", ".utoc")) for f in files):
            return cur.resolve()
        # 剪枝明显无关的大目录
        dirs[:] = [d for d in dirs if d.lower() not in (".git", "logs", "saved", "cache", "crashreportclient")]

    raise FileNotFoundError(
        f"未在指定路径找到游戏 .pak 文件：{p}\n"
        r"请选择 <游戏安装目录>\Win64\NRC\Content\Paks 目录或安卓 .apk 文件"
    )


def _extract_usage_row(pid: int, item: dict) -> tuple | None:
    if not isinstance(item, dict):
        return None
    if item.get("data_status") not in (None, "ok"):
        return None
    nat_src = item.get("nature_usage") or []
    sk_src = item.get("skill_usage") or []
    if not nat_src and not sk_src:
        return None
    nat = [(x.get("name", ""), float(x.get("percent", 0))) for x in nat_src[:5] if x.get("name")]
    sk = [(int(x["id"]), x.get("name", ""), float(x.get("percent", 0))) for x in sk_src[:8] if x.get("id") is not None]
    return (int(pid), json.dumps(nat, ensure_ascii=False), json.dumps(sk, ensure_ascii=False))


def import_usage_json(json_path: Path | str, db_path: Path | str | None = None) -> dict:
    target = Path(db_path) if db_path else paths.db_path()
    raw = json.loads(Path(json_path).read_text(encoding="utf-8"))
    pets = raw.get("pets") if isinstance(raw, dict) and isinstance(raw.get("pets"), dict) else raw
    if not isinstance(pets, dict):
        raise ValueError("JSON 格式无效：需要包含 pets 映射对象")
    rows = []
    for k, v in pets.items():
        try:
            pid = int(k)
        except (TypeError, ValueError):
            continue
        r = _extract_usage_row(pid, v)
        if r:
            rows.append(r)
    db = sqlite3.connect(str(target))
    try:
        db.executemany("INSERT OR REPLACE INTO pvp_usage VALUES(?,?,?)", rows)
        db.execute("INSERT OR REPLACE INTO meta VALUES('usage_updated_at', ?)", (_now(),))
        db.commit()
    finally:
        db.close()
    return {"updated": len(rows)}


def classify_buff_flags(
    buff_row: dict[str, Any] | None,
    *,
    name: str = "",
    desc: str = "",
    mods: dict[str, Any] | None = None,
) -> tuple[int, int]:
    """判定 Buff 生命周期标志 -> (clean_on_rest, is_area)。

    规则（来自游戏 BUFF_CONF 与 all.pb BuffGroupSign）：
    - `is_area = 1`：buff_groupsigns 含 26 (BGS_AREA)，或 type==4 且 type_id=='4'（场地/阵营印记，换宠留在场上）
    - `clean_on_rest = 1`：BUFF_CONF.is_clean_when_rest 为真（离场/切宠休息时自动清除的临时 Buff）
    - `clean_on_rest = 0, is_area = 0`：跟随精灵自身的持久 Buff（如冻结、萌化、永久属性提升）
    """
    row = buff_row if isinstance(buff_row, dict) else {}
    has_raw = any(k in row for k in ("buff_groupsigns", "is_clean_when_rest", "type", "type_id"))
    if has_raw:
        signs = row.get("buff_groupsigns") or []
        is_area = 1 if (
            (isinstance(signs, list) and 26 in signs)
            or (row.get("type") == 4 and str(row.get("type_id") or "") == "4")
        ) else 0
        if is_area:
            return (0, 1)
        return (1 if row.get("is_clean_when_rest") else 0, 0)

    # 仅在旧版扁平 JSON 缺少原生字段时使用语义回退
    nm = name or (row.get("name") or "")
    ds = desc or _strip_tags(row.get("desc") or "")
    if (mods and mods.get("carryToSwarm")) or (
        "印记" in nm and any(k in ds for k in ("换上场", "更换入场", "场上", "印记，"))
    ):
        return (0, 1)
    if any(k in nm for k in ("冻结", "萌化")) or "永久" in ds:
        return (0, 0)
    return (1, 0)


def _ensure_buff_scope_columns(db: sqlite3.Connection) -> None:
    cols = {r[1] for r in db.execute("PRAGMA table_info(buffs)")}
    if "clean_on_rest" not in cols:
        db.execute("ALTER TABLE buffs ADD COLUMN clean_on_rest INTEGER NOT NULL DEFAULT 1")
    if "is_area" not in cols:
        db.execute("ALTER TABLE buffs ADD COLUMN is_area INTEGER NOT NULL DEFAULT 0")


def derive_buff_mods(
    buff_row: dict[str, Any],
    buffbase_rows: dict[str, dict[str, Any]] | None = None,
    existing_mods: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """根据 BUFF_CONF.buff_base_ids 与 BUFFBASE_CONF 推导战斗乘区修正。

    若数据库中已有人工校对的修正（existing_mods），优先保留人工校对值，
    新版本新增 Buff 则自动从 BUFFBASE_CONF 参数推导出攻防/速度/威力修正。
    """
    if existing_mods:
        return dict(existing_mods)
    if not buffbase_rows:
        return {}
    base_ids = buff_row.get("buff_base_ids") or []
    if not isinstance(base_ids, list):
        return {}

    acc: dict[str, float] = {}
    for bbid in base_ids:
        bb = buffbase_rows.get(str(bbid))
        if not isinstance(bb, dict):
            continue
        bp = bb.get("buffbase_param") or []
        if not isinstance(bp, list):
            continue
        vals = [
            (entry.get("params") or []) if isinstance(entry, dict) else []
            for entry in bp
        ]
        # 3 参数属性增减 Buff: [attr_id], [mode(0=默认/固定, 1=百分比)], [value(万分比或定值)]
        if len(vals) == 3 and all(len(v) >= 1 for v in vals):
            a0, a1, a2 = vals[0][0], vals[1][0], vals[2][0]
            if a0 in _BUFFBASE_ATTR_PCT and isinstance(a2, (int, float)):
                key, sign = _BUFFBASE_ATTR_PCT[a0]
                acc[key] = acc.get(key, 0.0) + sign * (float(a2) / 100.0)
            elif a0 == 6 and isinstance(a2, (int, float)):
                if a1 == 1:
                    acc["speedPercent"] = acc.get("speedPercent", 0.0) + (float(a2) / 100.0)
                elif a1 == 0:
                    acc["speedFlat"] = acc.get("speedFlat", 0.0) + float(a2)
        # 12 参数技能威力 Buff: vals[4]=[1(百分比)/2(固定威力)], vals[5]=[数值]
        elif len(vals) >= 6 and len(vals[4]) >= 1 and len(vals[5]) >= 1:
            mode, amount = vals[4][0], vals[5][0]
            # 仅对无特定元素限制的通用威力加生效（vals[0]==[0]）
            if vals[0] == [0] and isinstance(amount, (int, float)) and amount != 0:
                if mode == 1:
                    acc["powerPercent"] = acc.get("powerPercent", 0.0) + (float(amount) / 100.0)
                elif mode == 2:
                    acc["flatPowerBonus"] = acc.get("flatPowerBonus", 0.0) + float(amount)

    return {k: _clean_num(v) for k, v in acc.items() if abs(v) > 1e-9}


def _apply_tables_to_lite_db(
    *,
    petbase: dict[str, dict[str, Any]] | None,
    level_skill: dict[str, dict[str, Any]] | None,
    skill: dict[str, dict[str, Any]] | None,
    buff: dict[str, dict[str, Any]] | None,
    buffbase: dict[str, dict[str, Any]] | None = None,
    buff_calc_map: dict[str, dict[str, Any]] | None = None,
    db_path: Path | str | None = None,
    extra_meta: dict[str, str] | None = None,
) -> dict[str, int]:
    """将解码后的基础表原子增量写入 roco_lite.sqlite。"""
    target = Path(db_path) if db_path else paths.db_path()
    db = sqlite3.connect(str(target), timeout=15.0)
    res = {"pets": 0, "skills": 0, "buffs": 0}
    try:
        db.execute("BEGIN")
        if petbase:
            lv = level_skill or {}
            rows = []
            for pid, p in petbase.items():
                if not isinstance(p, dict) or not p.get("hp_max_race"):
                    continue
                tys = [ELEMENT_BY_ID.get(t) for t in (p.get("unit_type") or [])]
                tys = [t for t in tys if t]
                lv_entry = lv.get(str(p.get("level_skill_conf_id")), {}) or {}
                pool = [x["param"] for x in (lv_entry.get("level") or []) if isinstance(x, dict) and "param" in x]
                rows.append((
                    int(pid),
                    (p.get("name") or "").strip(),
                    ",".join(tys),
                    int(p["hp_max_race"]),
                    int(p.get("phy_attack_race") or 0),
                    int(p.get("spe_attack_race") or 0),
                    int(p.get("phy_defence_race") or 0),
                    int(p.get("spe_defence_race") or 0),
                    int(p.get("speed_race") or 0),
                    int(p.get("max_energy") or 10),
                    int(p.get("pet_feature") or 0),
                    ",".join(str(x) for x in pool),
                ))
            db.executemany("INSERT OR REPLACE INTO pets VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", rows)
            res["pets"] = len(rows)

        if skill:
            existing = {r[0]: r for r in db.execute("SELECT id,element,category,power FROM skills")}
            rows = []
            for sid, s in skill.items():
                if not isinstance(s, dict):
                    continue
                sid_i = int(sid)
                dam = s.get("dam_para") or [0]
                power = int(dam[0]) if dam and isinstance(dam[0], (int, float)) and dam[0] <= 1000 else 0
                cat = {2: "physical", 3: "magical", 4: "adaptive"}.get(s.get("damage_type"), "status")
                if power == 0 and cat != "status":
                    cat = "status"
                elem = ELEMENT_BY_ID.get(s.get("skill_dam_type")) or "普通"
                if sid_i in existing and power == 0:
                    _, elem, cat, power = existing[sid_i]
                cost_arr = s.get("energy_cost") or [0]
                cost = cost_arr[0] if isinstance(cost_arr, list) and cost_arr else (cost_arr if isinstance(cost_arr, (int, float)) else 0)
                rows.append((
                    sid_i,
                    (s.get("name") or "").strip(),
                    elem,
                    cat,
                    int(power),
                    int(cost or 0),
                    int(s.get("skill_priority") or 0),
                    _strip_tags(s.get("desc") or ""),
                ))
            db.executemany("INSERT OR REPLACE INTO skills VALUES(?,?,?,?,?,?,?,?)", rows)
            res["skills"] = len(rows)

        if buff:
            _ensure_buff_scope_columns(db)
            existing_mods = {}
            for bid_i, mjson in db.execute("SELECT id, mods FROM buffs"):
                try:
                    parsed = json.loads(mjson or "{}")
                    if isinstance(parsed, dict) and parsed:
                        existing_mods[bid_i] = parsed
                except Exception:
                    pass
            bmap = buff_calc_map or {}
            rows = []
            for bid, b in buff.items():
                if not isinstance(b, dict):
                    continue
                bid_i = int(bid)
                raw_map = bmap.get(str(bid))
                if isinstance(raw_map, dict):
                    mods = {
                        k: v for k, v in raw_map.items()
                        if k not in ("id", "name", "desc", "typeId", "baseIds")
                    }
                else:
                    mods = derive_buff_mods(b, buffbase, existing_mods.get(bid_i))
                bname = (b.get("name") or "").strip()
                bdesc = _strip_tags(b.get("desc") or "")
                clean_rest, is_area = classify_buff_flags(b, name=bname, desc=bdesc, mods=mods)
                rows.append((
                    bid_i,
                    bname,
                    bdesc,
                    json.dumps(mods, ensure_ascii=False),
                    clean_rest,
                    is_area,
                ))
            db.executemany(
                "INSERT OR REPLACE INTO buffs(id,name,desc,mods,clean_on_rest,is_area) VALUES(?,?,?,?,?,?)",
                rows,
            )
            res["buffs"] = len(rows)

        if any(res.values()):
            db.execute("INSERT OR REPLACE INTO meta VALUES('data_updated_at', ?)", (_now(),))
            if extra_meta:
                for k, v in extra_meta.items():
                    db.execute("INSERT OR REPLACE INTO meta VALUES(?, ?)", (str(k), str(v)))
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
    return res


def import_authority_dir(auth_dir: Path | str, db_path: Path | str | None = None) -> dict:
    """从解包表目录增量更新。

    同时兼容两种目录结构：
    1) 旧版扁平 JSON 目录（含 `petbase.json` / `skill.json` / `level_skill.json` / `buff.json`）
    2) 游戏 Pak 解包目录（含 `BinDataCompressed/PETBASE_CONF.bytes` 或 `.json` 等，自动走 Bin 解码链路）
    """
    base = Path(auth_dir)
    if bin_decoder.locate_bin_root(base) is not None:
        return import_parsed_dir(base, db_path=db_path)

    sub = base / "authority" if (base / "authority").is_dir() else base
    pb_file = sub / "petbase.json"
    lv_file = sub / "level_skill.json"
    sk_file = sub / "skill.json"
    bf_file = sub / "buff.json"
    bm_file = base / "roco_buff_calc_map.json"

    petbase = json.loads(pb_file.read_text(encoding="utf-8")) if pb_file.exists() else None
    level_skill = json.loads(lv_file.read_text(encoding="utf-8")) if lv_file.exists() else None
    skill = json.loads(sk_file.read_text(encoding="utf-8")) if sk_file.exists() else None
    buff = json.loads(bf_file.read_text(encoding="utf-8")) if bf_file.exists() else None
    bmap = json.loads(bm_file.read_text(encoding="utf-8")) if bm_file.exists() else None

    return _apply_tables_to_lite_db(
        petbase=petbase,
        level_skill=level_skill,
        skill=skill,
        buff=buff,
        buff_calc_map=bmap,
        db_path=db_path,
    )


# ---------------------------------------------------------------------------
# all.pb -> rkpp_data.sqlite proto_schema / pb_message / opcode 同步
# ---------------------------------------------------------------------------

def _qual_pb_type(type_name: str, known_pkgs: set[str]) -> str:
    """将 `.Next.BattleDeadInfo.DeadType` 规范化为 `BattleDeadInfo.DeadType`（仅剥离包名前缀）。"""
    if not type_name:
        return ""
    s = type_name.lstrip(".")
    for pkg in sorted(known_pkgs, key=len, reverse=True):
        if pkg and s.startswith(pkg + "."):
            return s[len(pkg) + 1:]
    return s


def build_proto_schema_from_fds(fds_bytes: bytes) -> dict[str, Any]:
    """从游戏 all.pb (FileDescriptorSet) 构建 rkpp_analysis 所需的 proto_schema 与索引。"""
    from google.protobuf import descriptor_pb2  # noqa: WPS433

    fds = descriptor_pb2.FileDescriptorSet()
    fds.ParseFromString(fds_bytes)

    known_pkgs = {fd.package for fd in fds.file if fd.package}
    messages: dict[str, dict[str, Any]] = {}
    enums: dict[str, dict[str, Any]] = {}
    pb_messages: dict[str, dict[str, Any]] = {}
    zone_opcodes: dict[int, str] = {}

    def _walk_enum(ed, prefix: str, qual_prefix: str, pkg: str, pfile: str) -> None:
        full = f"{prefix}.{ed.name}" if prefix else f".{ed.name}"
        qual = f"{qual_prefix}.{ed.name}" if qual_prefix else ed.name
        vals = {str(v.number): v.name for v in ed.value}
        e_obj = {
            "values": vals,
            "meta": {"source_full_name": full, "proto_file": pfile, "package": pkg},
        }
        enums[qual] = e_obj
        if qual != ed.name:
            enums.setdefault(ed.name, e_obj)
        if ed.name == "ZoneSvrCmd":
            for v in ed.value:
                zone_opcodes[int(v.number)] = v.name

    def _walk_msg(md, prefix: str, qual_prefix: str, parent_name: str, pkg: str, pfile: str) -> None:
        full = f"{prefix}.{md.name}" if prefix else f".{md.name}"
        qual = f"{qual_prefix}.{md.name}" if qual_prefix else md.name
        fields_dict: dict[str, dict[str, Any]] = {}
        for f in md.field:
            tname, wire = _PB_TYPE_INFO.get(f.type, ("uint64", 0))
            entry: dict[str, Any] = {"name": f.name, "type": tname, "wire": wire}
            if f.label == descriptor_pb2.FieldDescriptorProto.LABEL_REPEATED:
                entry["repeated"] = True
            if f.type == descriptor_pb2.FieldDescriptorProto.TYPE_MESSAGE:
                entry["type"] = _qual_pb_type(f.type_name, known_pkgs)
                entry["message"] = True
            elif f.type == descriptor_pb2.FieldDescriptorProto.TYPE_ENUM:
                entry["type"] = _qual_pb_type(f.type_name, known_pkgs)
                entry["enum"] = True
            fields_dict[str(f.number)] = entry

        m_obj = {
            "meta": {
                "parent": parent_name or "-",
                "opcode": "-",
                "source_full_name": full,
                "proto_file": pfile,
                "package": pkg,
            },
            "fields": fields_dict,
        }
        messages[qual] = m_obj
        if qual != md.name:
            messages.setdefault(md.name, m_obj)
        pb_messages[full] = {
            "full_name": full.lstrip("."),
            "name": qual,
            "package": pkg,
            "proto_file": pfile,
        }
        for ne in md.enum_type:
            _walk_enum(ne, full, qual, pkg, pfile)
        for nm in md.nested_type:
            _walk_msg(nm, full, qual, qual, pkg, pfile)

    for fd in fds.file:
        pkg = fd.package or ""
        pfile = fd.name or ""
        prefix = f".{pkg}" if pkg else ""
        for ed in fd.enum_type:
            _walk_enum(ed, prefix, "", pkg, pfile)
        for md in fd.message_type:
            _walk_msg(md, prefix, "", "-", pkg, pfile)

    proto_schema = {
        "_generated_by": "RocoTactics.updater",
        "_source": "all.pb",
        "messages": messages,
        "enums": enums,
    }
    return {
        "proto_schema": proto_schema,
        "pb_messages": pb_messages,
        "zone_opcodes": zone_opcodes,
    }


def _pack(obj: Any) -> bytes:
    return msgpack.packb(obj, use_bin_type=True)


def _invalidate_rkpp_caches() -> None:
    """若抓包模块已加载，通知其清空 SQLite 与 schema 缓存以立即热生效。"""
    for mod_name in ("Data", "capture.rkpp.Data", "rkpp_analysis", "capture.rkpp.rkpp_analysis"):
        mod = sys.modules.get(mod_name)
        if mod is not None and hasattr(mod, "invalidate_cache"):
            try:
                mod.invalidate_cache()
            except Exception:
                pass


def sync_rkpp_database(
    tables: dict[str, dict[str, dict[str, Any]]],
    all_pb_path: Path | str | None = None,
    rkpp_db_path: Path | str | None = None,
) -> dict[str, int]:
    """同步更新 capture/rkpp/rkpp_data.sqlite（实体表 + all.pb 协议描述符）。"""
    target = Path(rkpp_db_path) if rkpp_db_path else paths.rkpp_db_path()
    stats = {"entities": 0, "proto_messages": 0, "proto_enums": 0}
    if not target.exists():
        return stats

    _invalidate_rkpp_caches()

    kind_mapping = [
        ("attr", "ATTRIBUTE_CONF"),
        ("buff", "BUFF_CONF"),
        ("buffbase", "BUFFBASE_CONF"),
        ("monster", "MONSTER_CONF"),
        ("monster_skillbank", "MONSTER_SKILLBANK_CONF"),
        ("pet", "PET_CONF"),
        ("pet_skill", "LEVEL_SKILL_CONF"),
        ("skill", "SKILL_CONF"),
        ("special_move", "SPECIAL_MOVE_CONF"),
    ]

    db = sqlite3.connect(str(target), timeout=15.0)
    try:
        db.execute("BEGIN")
        for kind, tname in kind_mapping:
            src = tables.get(tname)
            if not src:
                continue
            rows = []
            for key_str, row in src.items():
                if not isinstance(row, dict):
                    continue
                try:
                    rid = int(row.get("id") if row.get("id") is not None else key_str)
                except (TypeError, ValueError):
                    continue
                payload = dict(row)
                if kind == "attr":
                    aname = payload.get("attribute_name") or payload.get("name") or payload.get("editor_name")
                    payload["id"] = rid
                    if aname:
                        payload["name"] = aname
                    payload["is_percent"] = bool(payload.get("is_percent_attr"))
                    name_col = aname
                elif kind == "pet_skill":
                    lv = payload.get("level") or []
                    payload["level_skills"] = [
                        x["param"] for x in lv if isinstance(x, dict) and "param" in x
                    ]
                    name_col = payload.get("name")
                else:
                    name_col = payload.get("name") if isinstance(payload.get("name"), str) else None
                rows.append((kind, rid, name_col, _pack(payload)))

            if rows:
                db.executemany(
                    "INSERT OR REPLACE INTO entity(kind, id, name, payload_msgpack) VALUES(?,?,?,?)",
                    rows,
                )
                stats["entities"] += len(rows)

        if all_pb_path and Path(all_pb_path).is_file():
            pb_bytes = Path(all_pb_path).read_bytes()
            sha = hashlib.sha256(pb_bytes).hexdigest().upper()
            db.execute(
                "INSERT OR REPLACE INTO blob_store(name, sha256, data) VALUES(?,?,?)",
                ("all.pb", sha, pb_bytes),
            )
            built = build_proto_schema_from_fds(pb_bytes)
            ps = built["proto_schema"]
            db.execute(
                "INSERT OR REPLACE INTO kv(kind, key, payload_msgpack) VALUES(?,?,?)",
                ("proto_schema", "root", _pack(ps)),
            )
            pb_rows = [
                (full, meta["full_name"], meta["proto_file"], _pack(meta))
                for full, meta in built["pb_messages"].items()
            ]
            if pb_rows:
                db.executemany(
                    "INSERT OR REPLACE INTO pb_message(name, full_name, proto_file, payload_msgpack) VALUES(?,?,?,?)",
                    pb_rows,
                )
            # 补充新出现的 ZoneSvrCmd opcode（保留已有人工标注的 direction/category/pair）
            existing_ops = {r[0] for r in db.execute("SELECT opcode FROM opcode")}
            new_op_rows = []
            for op_val, op_name in built["zone_opcodes"].items():
                if op_val in existing_ops or op_val <= 0:
                    continue
                upper = op_name.upper()
                direction = "c2s" if upper.endswith("_REQ") else ("s2c" if upper.endswith(("_RSP", "_NTY", "_NTF")) else "unknown")
                payload = {
                    "name": op_name,
                    "full_name": f".Next.{op_name}",
                    "decode_as": op_name,
                    "direction": direction,
                    "category": "zone",
                    "hex": f"0x{op_val:04X}",
                    "schema_status": "generated" if op_name in ps["messages"] else "missing_message",
                }
                new_op_rows.append((op_val, op_name, payload["full_name"], op_name, direction, "zone", _pack(payload)))
            if new_op_rows:
                db.executemany(
                    "INSERT OR REPLACE INTO opcode(opcode, name, full_name, decode_as, direction, category, payload_msgpack) "
                    "VALUES(?,?,?,?,?,?,?)",
                    new_op_rows,
                )
            stats["proto_messages"] = len(ps["messages"])
            stats["proto_enums"] = len(ps["enums"])

        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

    _invalidate_rkpp_caches()
    return stats


def import_parsed_dir(
    parsed_dir: Path | str,
    db_path: Path | str | None = None,
    rkpp_db_path: Path | str | None = None,
    on_status: Callable[[str], None] | None = None,
    extra_meta: dict[str, str] | None = None,
) -> dict[str, Any]:
    """从游戏解包目录（含 ScriptC/Data/Bin 与可选 PB/all.pb）解码并更新全部本地数据库。"""
    bin_root = bin_decoder.locate_bin_root(parsed_dir)
    if bin_root is None:
        raise FileNotFoundError(
            f"未在目录中找到 BinDataCompressed：{parsed_dir}\n"
            "请确认指向有效的游戏解包根目录或 Bin 目录"
        )

    all_tables = CORE_BIN_TABLES + RKPP_EXTRA_TABLES
    decoded: dict[str, dict[str, dict[str, Any]]] = {}
    for idx, tname in enumerate(all_tables, 1):
        if on_status:
            on_status(f"正在解码数据表 ({idx}/{len(all_tables)})：{tname}…")
        rows = bin_decoder.decode_bin_table(bin_root, tname)
        if rows is not None:
            decoded[tname] = rows

    if not any(decoded.get(t) for t in ("PETBASE_CONF", "SKILL_CONF", "BUFF_CONF")):
        raise RuntimeError(
            f"在 {bin_root / 'BinDataCompressed'} 下未解码出 PETBASE_CONF / SKILL_CONF / BUFF_CONF"
        )

    if on_status:
        on_status("正在写入 roco_lite.sqlite…")
    lite_res = _apply_tables_to_lite_db(
        petbase=decoded.get("PETBASE_CONF"),
        level_skill=decoded.get("LEVEL_SKILL_CONF"),
        skill=decoded.get("SKILL_CONF"),
        buff=decoded.get("BUFF_CONF"),
        buffbase=decoded.get("BUFFBASE_CONF"),
        db_path=db_path,
        extra_meta=extra_meta,
    )

    all_pb = bin_decoder.locate_all_pb(parsed_dir)
    if on_status:
        on_status("正在同步抓包协议库 rkpp_data.sqlite…")
    rkpp_res = sync_rkpp_database(decoded, all_pb_path=all_pb, rkpp_db_path=rkpp_db_path)

    return {
        **lite_res,
        "rkpp_entities": rkpp_res["entities"],
        "proto_messages": rkpp_res["proto_messages"],
        "proto_enums": rkpp_res["proto_enums"],
        "decoded_tables": sorted(decoded.keys()),
    }


def unpack_paks(
    paks_path: Path | str,
    out_dir: Path | str | None = None,
    aes_key: str = "",
    force: bool = False,
    unpacker_path: Path | str | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    on_status: Callable[[str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """调用内置 NrcUnpack.exe 从本地游戏 Paks 目录或 .apk 提取数据表与 all.pb。"""
    resolved = resolve_paks_path(paks_path)
    exe = Path(unpacker_path) if unpacker_path else paths.unpacker_exe()
    if not exe.is_file():
        raise FileNotFoundError(
            f"缺少内置解包工具：{exe}\n"
            "请确认 tools/NrcUnpack.exe 完整（或重新运行发布构建脚本）"
        )

    cache_root = paths.unpack_cache_dir()
    target_out = Path(out_dir) if out_dir else (cache_root / "parsed")
    native_cache = cache_root / "native"
    target_out.mkdir(parents=True, exist_ok=True)
    native_cache.mkdir(parents=True, exist_ok=True)

    cmd = [
        str(exe),
        "--paks", str(resolved),
        "--out", str(target_out),
        "--aes", (aes_key or "").strip() or DEFAULT_AES_KEY,
        "--cache", str(native_cache),
    ]
    for flt in PAK_DEFAULT_FILTERS:
        cmd.extend(["--filter", flt])
    if force:
        cmd.append("--force")

    if on_status:
        on_status(f"正在挂载游戏包：{resolved}…")

    creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=creationflags,
    )

    mounted_vfs = 0
    mounted_files = 0
    exported = 0
    skipped = 0
    failed = 0
    tail_lines: list[str] = []

    assert proc.stdout is not None
    try:
        for raw_line in proc.stdout:
            if cancel_check and cancel_check():
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                raise RuntimeError("用户已取消更新")

            line = raw_line.strip()
            if not line:
                continue
            tail_lines.append(line)
            if len(tail_lines) > 30:
                tail_lines.pop(0)

            parts = line.split()
            if parts[0] == "MOUNTED" and len(parts) >= 3:
                mounted_vfs, mounted_files = int(parts[1]), int(parts[2])
                if on_status:
                    on_status(f"已挂载 {mounted_vfs} 个 pak 包（{mounted_files} 文件），正在筛选数据表…")
            elif parts[0] == "TOTAL" and len(parts) >= 3:
                tot, skp = int(parts[1]), int(parts[2])
                skipped = skp
                if on_status:
                    on_status(f"正在解包数据表（待导出 {tot} 项，增量跳过 {skp} 项）…")
                if on_progress and tot > 0:
                    on_progress(0, tot)
            elif parts[0] == "PROGRESS" and len(parts) >= 3:
                if on_progress:
                    on_progress(int(parts[1]), int(parts[2]))
            elif parts[0] == "DONE" and len(parts) >= 4:
                exported, skipped, failed = int(parts[1]), int(parts[2]), int(parts[3])
    finally:
        rc = proc.wait()

    if rc not in (0, 2):
        detail = "\n".join(tail_lines[-8:])
        raise RuntimeError(f"解包工具退出异常 (code={rc})：\n{detail}")

    return {
        "paks_path": str(resolved),
        "out_dir": str(target_out),
        "mounted_vfs": mounted_vfs,
        "mounted_files": mounted_files,
        "exported": exported,
        "skipped": skipped,
        "failed": failed,
    }


def import_paks(
    paks_path: Path | str,
    db_path: Path | str | None = None,
    rkpp_db_path: Path | str | None = None,
    aes_key: str = "",
    force: bool = False,
    unpacker_path: Path | str | None = None,
    work_dir: Path | str | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    on_status: Callable[[str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """完整 Pak 同步：NrcUnpack 提取 Bin+PB -> 纯 Python 解码 -> 更新本地数据库与协议库。"""
    unpack_info = unpack_paks(
        paks_path=paks_path,
        out_dir=work_dir,
        aes_key=aes_key,
        force=force,
        unpacker_path=unpacker_path,
        on_progress=on_progress,
        on_status=on_status,
        cancel_check=cancel_check,
    )
    if cancel_check and cancel_check():
        raise RuntimeError("用户已取消更新")

    parsed_res = import_parsed_dir(
        parsed_dir=unpack_info["out_dir"],
        db_path=db_path,
        rkpp_db_path=rkpp_db_path,
        on_status=on_status,
        extra_meta={
            "paks_updated_at": _now(),
            "paks_source": unpack_info["paks_path"],
            "paks_mounted_count": str(unpack_info["mounted_vfs"]),
        },
    )
    return {**unpack_info, **parsed_res}


def fetch_pvp_usage_api(
    db_path: Path | str | None = None,
    endpoint: str = DEFAULT_USAGE_API,
    token: str = "",
    team_type: int = 2,
    pet_ids: list[int] | None = None,
    timeout: float = 8.0,
    on_progress: Callable[[int, int], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> dict:
    """从在线 PvP 统计接口拉取最新配招/性格使用率并增量写入数据库。"""
    target = Path(db_path) if db_path else paths.db_path()
    db = sqlite3.connect(str(target), timeout=15.0)
    try:
        if pet_ids is None:
            pet_ids = [r[0] for r in db.execute("SELECT pet_id FROM pvp_usage ORDER BY pet_id")]
            if not pet_ids:
                pet_ids = [r[0] for r in db.execute("SELECT id FROM pets ORDER BY id")]
    finally:
        db.close()

    headers = {"User-Agent": "RocoTactics/1.0", "Accept": "application/json"}
    if token.strip():
        headers["Authorization"] = token.strip() if " " in token.strip() else f"Bearer {token.strip()}"

    rows, skipped, failed = [], 0, 0
    total = len(pet_ids)
    for idx, pid in enumerate(pet_ids, 1):
        if cancel_check and cancel_check():
            break
        qs = urllib.parse.urlencode({"pet_id": pid, "mode": "pvp", "team_type": team_type})
        req = urllib.request.Request(f"{endpoint}?{qs}", headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
            payload = data.get("data") if isinstance(data, dict) and isinstance(data.get("data"), dict) else data
            row = _extract_usage_row(pid, payload)
            if row:
                rows.append(row)
            else:
                skipped += 1
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                return {
                    "updated": 0, "skipped": skipped, "failed": failed + 1,
                    "error": f"接口鉴权失败 (HTTP {e.code})：该接口需要有效的 Token / Authorization",
                }
            failed += 1
        except Exception as e:
            failed += 1
            if failed >= 5 and not rows:
                return {"updated": 0, "skipped": skipped, "failed": failed, "error": f"连续请求失败：{e}"}
        if on_progress:
            on_progress(idx, total)

    if rows:
        db = sqlite3.connect(str(target))
        try:
            db.executemany("INSERT OR REPLACE INTO pvp_usage VALUES(?,?,?)", rows)
            db.execute("INSERT OR REPLACE INTO meta VALUES('usage_updated_at', ?)", (_now(),))
            db.commit()
        finally:
            db.close()
    return {"updated": len(rows), "skipped": skipped, "failed": failed, "error": ""}


def one_click_update(
    *,
    paks_path: Path | str = "",
    aes_key: str = "",
    sync_usage: bool = False,
    endpoint: str = DEFAULT_USAGE_API,
    token: str = "",
    team_type: int = 2,
    usage_json: Path | str = "",
    force_unpack: bool = False,
    db_path: Path | str | None = None,
    rkpp_db_path: Path | str | None = None,
    unpacker_path: Path | str | None = None,
    work_dir: Path | str | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    on_status: Callable[[str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """一键式全量更新入口：
    1. 从本地游戏 Paks 目录解包并更新基础表（精灵/技能/Buff）与抓包协议库（rkpp_data.sqlite）
    2. 可选：同步导入本地或在线 PvP 热门配招统计
    """
    result: dict[str, Any] = {
        "ok": False,
        "pak": None,
        "usage": None,
        "warnings": [],
        "error": "",
    }

    has_pak = bool(str(paks_path or "").strip())
    has_usage_json = bool(str(usage_json or "").strip())

    if not has_pak and not sync_usage and not has_usage_json:
        result["error"] = "请先填写本地游戏 Paks 目录（或勾选在线同步热门配招）"
        return result

    if has_pak:
        try:
            result["pak"] = import_paks(
                paks_path=paks_path,
                db_path=db_path,
                rkpp_db_path=rkpp_db_path,
                aes_key=aes_key,
                force=force_unpack,
                unpacker_path=unpacker_path,
                work_dir=work_dir,
                on_progress=on_progress,
                on_status=on_status,
                cancel_check=cancel_check,
            )
        except Exception as e:
            result["error"] = str(e)
            return result

    if has_usage_json:
        try:
            if on_status:
                on_status("正在导入本地热门配招统计 JSON…")
            result["usage"] = import_usage_json(usage_json, db_path=db_path)
        except Exception as e:
            if has_pak:
                result["warnings"].append(f"热门配招导入失败：{e}")
            else:
                result["error"] = str(e)
                return result
    elif sync_usage:
        if on_status:
            on_status("正在在线拉取 PvP 热门配招统计…")
        u_res = fetch_pvp_usage_api(
            db_path=db_path,
            endpoint=endpoint or DEFAULT_USAGE_API,
            token=token,
            team_type=team_type,
            on_progress=on_progress,
            cancel_check=cancel_check,
        )
        result["usage"] = u_res
        if u_res.get("error"):
            if has_pak:
                result["warnings"].append(f"在线热门配招未更新：{u_res['error']}")
            else:
                result["error"] = u_res["error"]
                return result

    result["ok"] = True
    return result
