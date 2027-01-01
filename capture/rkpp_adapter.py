"""实时抓包桥接：调用项目内置 capture/rkpp 完成 抓包→解密→协议解析，并转成 BattleTracker 事件。

核心设计：
- 优先使用 rkpp_analysis 解出的完整 Protobuf Schema (`record["_decoded"]`)，完整支持 6v6 PVP。
- 动态维护 battle_unit_id -> (side, slot) 映射（不再写死 {1, 401}），自动识别敌我全部 6 宠、换宠、
  Buff 增删、血量/能量同步、技能释放与伤害结算。
- 不写 CSV / pcap，日志限 2MB 滚动；密钥保存在 RocoTactics/Key/latest.key。
"""
from __future__ import annotations

import logging
import logging.handlers
import queue
import sys
import threading
from pathlib import Path
from typing import Any, Callable

from core import paths as _paths
from core.constants import ELEMENT_BY_ID

ROOT = _paths.app_root()
RKPP_DIR = Path(__file__).resolve().parent / "rkpp"
KEY_DIR = _paths.key_dir()
LOG_PATH = _paths.log_path()

FALLBACK_SIDE = {1: "my", 401: "enemy"}
RESULT_TEXT = {"WIN": "胜利", "LOSE": "失败", "WIN_HP": "胜利", "LOSE_HP": "失败", "WIN_DEFEAT": "胜利"}


def _iv(v: Any) -> int | None:
    """提取 int / enum dict({'value': int})。"""
    if isinstance(v, dict):
        return _iv(v.get("value"))
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, int):
        return v
    if isinstance(v, str):
        try:
            return int(v)
        except ValueError:
            return None
    return None


def _ename(v: Any) -> str:
    if isinstance(v, dict) and isinstance(v.get("name"), str):
        return v["name"]
    return str(v) if v is not None else ""


def _as_list(v: Any) -> list:
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


def _norm_skill_id(v: Any) -> int | None:
    sid = _iv(v)
    if sid is None or sid <= 0:
        return None
    # 仅处理协议里放大 100 倍的 9 位技能 ID（如 704037000），避免误伤 7 位末尾为 00 的真实技能（如 7020400）
    return sid // 100 if sid >= 10_000_000 and sid % 100 == 0 else sid


def _decode_name(v: Any) -> str:
    if isinstance(v, str):
        # 可能是 utf-8 文本，也可能是 hex 编码字节
        if v and all(c in "0123456789abcdefABCDEF" for c in v) and len(v) % 2 == 0 and len(v) >= 6:
            try:
                t = bytes.fromhex(v).decode("utf-8")
                if t.isprintable():
                    return t
            except Exception:
                pass
        return v
    if isinstance(v, bytes):
        return v.decode("utf-8", "ignore")
    if isinstance(v, dict):
        for k in ("text", "utf8", "str", "value"):
            if isinstance(v.get(k), str):
                return v[k]
    return ""


# ---------------------------------------------------------------------------
# 协议摘要 + Schema 解码 → 规范化 BattleTracker 事件
# ---------------------------------------------------------------------------
def _is_wish_skill_id(sid: int | None) -> bool:
    return sid is not None and 7_700_000 <= int(sid) < 7_800_000


def _extract_active_skills(raw_list) -> list[int]:
    """从 PetSkillRoundData 列表提取有效常规 4 技能槽。

    - 过滤被克隆替换的 ORIGIN(1) 冗余占位；
    - 过滤额外愿力槽（sp_energy_skill != 0，或无槽位/超 4 号位的 770xxxx 愿力冲击）；
    - 保留真实占常规 1~4 号位的替换技能（如觉醒迪莫特性将 1 号位替换为愿力冲击）。
    """
    entries = [sr for sr in _as_list(raw_list) if isinstance(sr, dict)]
    if not entries:
        return []
    cloned_srcs: set[int] = set()
    cloned_pos: set[int] = set()
    for sr in entries:
        st_val = _iv(sr.get("skill_change_status"))
        if st_val == 2:
            src = _norm_skill_id(sr.get("change_src_skill") or sr.get("original_skill_id"))
            if src:
                cloned_srcs.add(src)
            pos = _iv(sr.get("pos"))
            if pos is not None:
                cloned_pos.add(pos)
    picked: list[tuple[int, int, int]] = []  # (pos_sort, order_idx, sid)
    seen: set[int] = set()
    for order_idx, sr in enumerate(entries):
        sid = _norm_skill_id(sr.get("skill_id") or sr.get("id"))
        if not sid:
            continue
        if (_iv(sr.get("sp_energy_skill")) or 0) != 0:
            continue
        pos = _iv(sr.get("pos"))
        orig = _norm_skill_id(sr.get("original_skill_id") or sr.get("change_src_skill"))
        if _is_wish_skill_id(sid):
            # 额外 5 号位愿力冲击（pos 为 None / 0 / >4 且非替换原槽位）不占常规 4 槽；
            # 觉醒迪莫将 1 号位替换为愿力冲击时 pos∈1..4 或带有 orig，正常保留
            if not ((pos is not None and 1 <= pos <= 4) or (orig is not None and not _is_wish_skill_id(orig))):
                continue
        elif pos is not None and pos > 4:
            continue
        st_val = _iv(sr.get("skill_change_status"))
        if st_val == 1 and (sid in cloned_srcs or (pos is not None and pos in cloned_pos)):
            continue
        if sid not in seen:
            seen.add(sid)
            pos_sort = pos if (pos is not None and 1 <= pos <= 4) else (100 + order_idx)
            picked.append((pos_sort, order_idx, sid))
    picked.sort(key=lambda x: (x[0], x[1]))
    return [sid for _, _, sid in picked]


def _pos_iv(v: Any) -> int | None:
    """提取严格大于 0 的正整数 ID（将 0/None 统一视为缺失，避免 unit_id=0 污染 unit_map）。"""
    val = _iv(v)
    return val if (val is not None and val > 0) else None


def _norm_pet_base_id(v: Any) -> int | None:
    val = _pos_iv(v)
    if val is None:
        return None
    return val % 900_000_000 if val >= 900_000_000 else val


class EventConverter:
    def __init__(self):
        self.my_pet_ids: set[int] = set()
        self.my_gids: set[int] = set()
        self.my_uin: int | None = None
        self.enemy_uin: int | None = None
        self._my_has_enemy_flag: bool = False
        self.unit_map: dict[int, tuple[str, int]] = {}  # battle_unit_id -> (side, slot_idx)
        self.gid_map: dict[tuple[str, int], int] = {}   # (side, pet_gid) -> slot_idx
        self.slot_meta: dict[str, dict[int, dict]] = {"my": {}, "enemy": {}}
        self.team_counts: dict[str, int] = {"my": 0, "enemy": 0}
        self._battle_key: tuple | None = None
        self._last_round_key: tuple | None = None
        self._seen: set = set()

    def reset_battle(self):
        self._seen.clear()
        self.unit_map.clear()
        self.gid_map.clear()
        self.slot_meta = {"my": {}, "enemy": {}}
        self.team_counts = {"my": 0, "enemy": 0}
        self.enemy_uin = None
        self._my_has_enemy_flag = False
        self._battle_key = None
        self._last_round_key = None

    def _lookup_unit(self, uid: Any) -> tuple[str | None, int | None]:
        """仅按已登记的 unit_map 精确查询 (side, slot)，不做任何 ID 段猜测。"""
        u = _pos_iv(uid)
        if u is None:
            return None, None
        return self.unit_map.get(u, (None, None))

    def _find_existing_slot(
        self,
        side: str,
        *,
        gid: int | None,
        base_id: int | None,
        max_hp: int,
        exclude_slot: int | None = None,
    ) -> int | None:
        """为再次切入场的宠物查找已有槽位，避免同宠反复切入占用多个栏位。"""
        if gid:
            hit = self.gid_map.get((side, gid))
            if hit is not None:
                return hit
        norm_bid = _norm_pet_base_id(base_id)
        if norm_bid is None:
            return None
        for sl, meta in self.slot_meta[side].items():
            if exclude_slot is not None and sl == exclude_slot:
                continue
            if meta.get("norm_base_id") != norm_bid:
                continue
            # 若双方都有明确且不同的 gid，说明是同种两只不同个体，不得合并
            m_gid = meta.get("gid")
            if gid and m_gid and gid != m_gid:
                continue
            m_hp = meta.get("max_hp") or 0
            if m_hp > 0 and max_hp > 0 and m_hp != max_hp:
                continue
            return sl
        return None

    def _record_slot_meta(self, side: str, slot: int, *, uid: int | None, gid: int | None,
                          base_id: int | None, max_hp: int) -> None:
        if uid:
            self.unit_map[uid] = (side, slot)
        if gid:
            self.gid_map[(side, gid)] = slot
        meta = self.slot_meta[side].setdefault(slot, {"norm_base_id": None, "max_hp": 0, "gid": None})
        norm_bid = _norm_pet_base_id(base_id)
        if norm_bid is not None:
            meta["norm_base_id"] = norm_bid
        if max_hp > 0:
            meta["max_hp"] = max_hp
        if gid:
            meta["gid"] = gid

    def _side_from_uin(self, uin: int | None) -> str | None:
        if not uin:
            return None
        if self.my_uin is not None and uin == self.my_uin:
            return "my"
        if self.enemy_uin is not None and uin == self.enemy_uin:
            return "enemy"
        if self.my_uin is not None and uin != self.my_uin:
            # 已知我方 UIN 且收到另一名玩家的非零 UIN → 必然是对手
            if self.enemy_uin is None:
                self.enemy_uin = uin
            return "enemy"
        return None

    @staticmethod
    def _pet_has_full_stats(pinfo: dict | None) -> bool:
        if not isinstance(pinfo, dict):
            return False
        inside = pinfo.get("battle_inside_pet_info") if isinstance(pinfo.get("battle_inside_pet_info"), dict) else {}
        battr = [_iv(x) or 0 for x in _as_list(inside.get("battle_attr"))]
        return len(battr) >= 7 and all(v > 0 for v in battr[1:7])

    def _side_from_pet_info(self, pinfo: dict | None, uid: int | None, role_uin: int | None = None,
                            side_hint: str | None = None) -> str | None:
        # 1) 精确命中已登记 unit_map 最权威
        known_side, _ = self._lookup_unit(uid)
        if known_side is not None:
            return known_side
        # 2) 归属 UIN（免疫红蓝方/B侧反转，优先级高于 is_player_enemy 与 ID 段猜测）
        inside = (pinfo.get("battle_inside_pet_info") if isinstance(pinfo, dict)
                  and isinstance(pinfo.get("battle_inside_pet_info"), dict) else {})
        s = self._side_from_uin(_iv(inside.get("owner_uin")))
        if s is not None:
            return s
        s = self._side_from_uin(role_uin)
        if s is not None:
            return s
        # 3) 上下文提示（例如 change_pet 中被换下的 rest_pet_id 所在阵营）
        if side_hint in ("my", "enemy"):
            return side_hint
        # 4) is_player_enemy 标记（仅当进场未观察到我方也带该标记时信任）
        if inside.get("is_player_enemy") is True and not self._my_has_enemy_flag:
            return "enemy"
        # 5) PvP 局内新出现且未在进场登记的单位：我方 6 宠已在进场完整登记，无六维或我方已满编时必为对手后排
        if self.unit_map:
            if isinstance(pinfo, dict) and not self._pet_has_full_stats(pinfo):
                return "enemy"
            if self.team_counts["my"] >= 6:
                return "enemy"
            u = _iv(uid)
            if u is not None:
                my_buckets = {k // 100 for k, (sd, _) in self.unit_map.items() if sd == "my"}
                en_buckets = {k // 100 for k, (sd, _) in self.unit_map.items() if sd == "enemy"}
                if my_buckets and en_buckets and my_buckets.isdisjoint(en_buckets):
                    if u // 100 in my_buckets:
                        return "my"
                    if u // 100 in en_buckets:
                        return "enemy"
            return None
        # 6) 仅在完全未见过进场包（unit_map 为空）的遗留/残缺抓包场景才启用旧 ID 段兜底
        side, _ = self._resolve_unit(uid, allow_fallback=True)
        return side

    def _ensure_pet_state(self, bp: dict, side_hint: str | None = None, uid_hint: int | None = None,
                          role_uin: int | None = None, active: bool = False,
                          exclude_slot: int | None = None, is_evolve: bool = False) -> dict | None:
        inside = bp.get("battle_inside_pet_info") if isinstance(bp.get("battle_inside_pet_info"), dict) else {}
        common = bp.get("battle_common_pet_info") if isinstance(bp.get("battle_common_pet_info"), dict) else {}
        uid = _pos_iv(inside.get("pet_id")) or _pos_iv(uid_hint)
        gid = _pos_iv(common.get("gid"))
        base_id = (_pos_iv(inside.get("base_conf_id")) or _pos_iv(common.get("base_conf_id"))
                   or _pos_iv(inside.get("conf_id")) or _pos_iv(common.get("conf_id")))
        battr = [_iv(x) or 0 for x in _as_list(inside.get("battle_attr"))]
        max_hp = battr[1] if len(battr) >= 2 and battr[1] > 0 else 0

        side, slot = self._lookup_unit(uid)
        if side is None:
            side = self._side_from_pet_info(bp, uid, role_uin, side_hint=side_hint)
        if side is None:
            return None
        if slot is None and not is_evolve:
            slot = self._find_existing_slot(
                side, gid=gid, base_id=base_id, max_hp=max_hp, exclude_slot=exclude_slot
            )
        if slot is None:
            slot = self.team_counts[side]
            self.team_counts[side] += 1
        parsed = self._parse_battle_pet(bp, side, slot, uid_override=uid)
        return {"kind": "pet_state", "side": side, "active": active or parsed.get("is_active", False), **parsed}

    def _resolve_unit(self, uid: Any, *, allow_fallback: bool = True) -> tuple[str | None, int | None]:
        u = _iv(uid)
        if u is None:
            return None, None
        if u in self.unit_map:
            return self.unit_map[u]
        # 若已通过进场包建立 unit_map，绝不用写死的 1..99->my 猜测（PvP 中敌方 2~6 号宠的 unit_id 同样可能在 1..99！）
        if not allow_fallback or self.unit_map:
            return None, None
        if u in FALLBACK_SIDE:
            return FALLBACK_SIDE[u], None
        if 1 <= u <= 99:
            return "my", None
        if 401 <= u <= 499:
            return "enemy", None
        return None, None

    def _parse_battle_pet(self, pinfo: dict, side: str, slot: int, *, uid_override: int | None = None) -> dict:
        inside = pinfo.get("battle_inside_pet_info") if isinstance(pinfo.get("battle_inside_pet_info"), dict) else {}
        common = pinfo.get("battle_common_pet_info") if isinstance(pinfo.get("battle_common_pet_info"), dict) else {}

        unit_id = _pos_iv(inside.get("pet_id")) or _pos_iv(uid_override)
        gid = _pos_iv(common.get("gid"))
        base_id = (_pos_iv(inside.get("base_conf_id")) or _pos_iv(common.get("base_conf_id"))
                   or _pos_iv(inside.get("conf_id")) or _pos_iv(common.get("conf_id")))
        name = _decode_name(inside.get("name")) or _decode_name(common.get("name")) or ""
        base_level = _iv(common.get("level")) or 60
        temp_level = _iv(inside.get("temp_level")) or 0
        level = temp_level if temp_level > 0 else base_level
        raw_pos = _iv(inside.get("pos"))
        pos = raw_pos or 0
        is_entered = bool(inside.get("is_entered")) or pos > 0
        # pos > 0 才代表当前在场；仅当包内未携带 pos 字段时才退回 is_entered（避免离场休整宠因 is_entered=True 误切前台）
        is_active = (pos > 0) if raw_pos is not None else bool(inside.get("is_entered"))

        # battle_attr[1..6] = hp, patk, matk, pdef, mdef, spd; battle_attr[25] = current_hp
        battr = [_iv(x) or 0 for x in _as_list(inside.get("battle_attr"))]
        stats = battr[1:7] if len(battr) >= 7 and any(battr[1:7]) else []
        max_hp = battr[1] if len(battr) >= 2 and battr[1] > 0 else 0
        raw_hp = battr[25] if len(battr) >= 26 else None
        dead_cnt = _iv(inside.get("dead_cnt")) or 0
        dead_round = _iv(inside.get("dead_round")) or 0
        if raw_hp is None or (raw_hp == 0 and max_hp > 0 and not is_entered and dead_cnt == 0 and dead_round == 0):
            cur_hp = max_hp
        else:
            cur_hp = max(0, raw_hp)

        max_energy = _iv(inside.get("max_energy"))
        energy = _iv(common.get("energy"))
        if energy is None and max_energy is not None:
            energy = max_energy

        # 技能列表：优先 skill_round_data（过滤克隆冗余），其次 common.skill.skill_data(is_equipped)
        skills: list[int] = _extract_active_skills(inside.get("skill_round_data"))
        if not skills and isinstance(common.get("skill"), dict):
            for sd in _as_list(common["skill"].get("skill_data")):
                if isinstance(sd, dict) and sd.get("is_equipped"):
                    sid = _norm_skill_id(sd.get("id"))
                    if sid and sid not in skills:
                        skills.append(sid)

        buffs: dict[int, int] = {}
        area_buff_ids: list[int] = []
        for bf in _as_list(inside.get("buffs")):
            if isinstance(bf, dict) and not bf.get("del_flag") and not bf.get("is_hidden"):
                bid = _iv(bf.get("buff_id"))
                if bid:
                    stk = _iv(bf.get("stack"))
                    buffs[bid] = max(1, stk) if stk is not None else 1
                    signs = [_iv(x) for x in _as_list(bf.get("group_sign"))]
                    if 26 in signs and bid not in area_buff_ids:
                        area_buff_ids.append(bid)
        if not buffs:
            for rbf in _as_list(inside.get("remain_buff_infos")):
                if isinstance(rbf, dict):
                    bid = _iv(rbf.get("buff_id"))
                    if bid:
                        stk = _iv(rbf.get("stack"))
                        buffs[bid] = max(1, stk) if stk is not None else 1

        extra_types: list[str] = []
        for es in _as_list(inside.get("extra_sdt")):
            if isinstance(es, dict):
                elem = ELEMENT_BY_ID.get(_iv(es.get("result")))
                if elem and elem not in extra_types:
                    extra_types.append(elem)

        self._record_slot_meta(side, slot, uid=unit_id, gid=gid, base_id=base_id, max_hp=max_hp)

        return {
            "unit_id": unit_id,
            "gid": gid,
            "pet_id": base_id,
            "name": name,
            "level": level,
            "base_level": base_level,
            "slot": slot,
            "max_hp": max_hp,
            "current_hp": cur_hp,
            "energy": energy,
            "max_energy": max_energy,
            "stats": stats if side == "my" else [],
            "skills": skills[:4] if side == "my" else [],
            "buffs": buffs,
            "area_buff_ids": area_buff_ids,
            "extra_types": extra_types,
            "is_active": is_active,
        }

    def _from_enter_decoded(self, decoded: dict) -> list[dict]:
        init = decoded.get("init_info") if isinstance(decoded.get("init_info"), dict) else None
        if not init:
            return []
        bkey = (_iv(init.get("battle_id")), _iv(decoded.get("data_seq_num")), _iv(decoded.get("round")))
        if bkey[0] is not None and bkey == self._battle_key:
            return []  # 双网卡重复 0x1316 直接跳过
        self.reset_battle()
        self._battle_key = bkey

        p_roles = _as_list(init.get("player_team"))
        e_roles = _as_list(init.get("enemy_team"))
        if not p_roles and not e_roles:
            return []

        # 确认 player_team 是否确实是我方（观战或 B 侧对局可能反转）
        battler_uin = _iv(init.get("battler_uin")) or self.my_uin
        swap = False
        if battler_uin and p_roles and e_roles:
            p_uins = {_iv((r.get("base") or {}).get("role_uin")) for r in p_roles if isinstance(r, dict)}
            e_uins = {_iv((r.get("base") or {}).get("role_uin")) for r in e_roles if isinstance(r, dict)}
            if battler_uin in e_uins and battler_uin not in p_uins:
                swap = True
        elif not battler_uin and p_roles and e_roles:
            # 未抓到登录包且无 battler_uin 时，优先按己方完整六维/技能池特征识别我方，再看 is_player_enemy
            p_all = [p for r in p_roles if isinstance(r, dict) for p in _as_list(r.get("pets")) if isinstance(p, dict)]
            e_all = [p for r in e_roles if isinstance(r, dict) for p in _as_list(r.get("pets")) if isinstance(p, dict)]
            p_full = any(self._pet_has_full_stats(p) for p in p_all)
            e_full = any(self._pet_has_full_stats(p) for p in e_all)
            if e_full and not p_full:
                swap = True
            elif not e_full and not p_full:
                p_enemy_flag = any(((p.get("battle_inside_pet_info") or {}).get("is_player_enemy") is True) for p in p_all)
                e_enemy_flag = any(((p.get("battle_inside_pet_info") or {}).get("is_player_enemy") is True) for p in e_all)
                if p_enemy_flag and not e_enemy_flag:
                    swap = True
        if swap:
            p_roles, e_roles = e_roles, p_roles

        if p_roles and isinstance(p_roles[0], dict):
            self.my_uin = _iv((p_roles[0].get("base") or {}).get("role_uin")) or self.my_uin
        if e_roles and isinstance(e_roles[0], dict):
            self.enemy_uin = _iv((e_roles[0].get("base") or {}).get("role_uin")) or self.enemy_uin
        self._my_has_enemy_flag = any(
            ((p.get("battle_inside_pet_info") or {}).get("is_player_enemy") is True)
            for r in p_roles if isinstance(r, dict)
            for p in _as_list(r.get("pets")) if isinstance(p, dict)
        )

        my_pets, en_pets = [], []
        for role in p_roles:
            if not isinstance(role, dict):
                continue
            for pinfo in _as_list(role.get("pets")):
                if isinstance(pinfo, dict):
                    my_pets.append(self._parse_battle_pet(pinfo, "my", len(my_pets)))
        for role in e_roles:
            if not isinstance(role, dict):
                continue
            for pinfo in _as_list(role.get("pets")):
                if isinstance(pinfo, dict):
                    en_pets.append(self._parse_battle_pet(pinfo, "enemy", len(en_pets)))
        self.team_counts = {"my": len(my_pets), "enemy": len(en_pets)}

        if not my_pets and not en_pets:
            return []
        return [{
            "kind": "battle_enter",
            "my": my_pets,
            "enemy": en_pets,
            "round": _iv(decoded.get("round")) or 1,
            "weather": _iv(decoded.get("weather_id")) or "",
        }]

    def _from_perform_cmd(self, pcmd: dict, opcode: int | None = None, is_preplay: bool = False) -> list[dict]:
        if not isinstance(pcmd, dict):
            return []
        evs: list[dict] = []
        rnd = _iv(pcmd.get("round"))
        seq_num = _iv(pcmd.get("seq_num"))

        for idx, info in enumerate(_as_list(pcmd.get("perform_info"))):
            if not isinstance(info, dict):
                continue
            ptype = _iv(info.get("type"))
            exec_idx = _iv(info.get("exec_index"))
            grp = _iv(info.get("group_id"))
            # 按逻辑字段去重（同一包经由虚拟网卡+物理网卡重复抓取时直接跳过）
            dkey = (opcode, rnd, seq_num, grp, exec_idx, idx, ptype)
            if dkey in self._seen:
                continue
            self._seen.add(dkey)

            sync = info.get("sync_data") if isinstance(info.get("sync_data"), dict) else {}
            pet_syncs = [x for x in _as_list(sync.get("pet_sync_info")) if isinstance(x, dict)]

            # 1) 技能释放 (BPT_SKILL_CAST = 1)
            if ptype == 1 and isinstance(info.get("skill_cast"), dict):
                sc = info["skill_cast"]
                uid = _iv(sc.get("caster_id"))
                side, slot = self._resolve_unit(uid)
                sid = _norm_skill_id(sc.get("skill_id"))
                perform_type = _iv(sc.get("type"))  # 1=SPT_ACTIVE, 2=SPT_PASSIVE, 3=SPT_COUNTER
                is_interupt = bool(sc.get("is_interupt") or sc.get("is_disable"))
                actual_cost = _iv(sc.get("actual_cost_energy"))
                energy_after = None
                for ps in pet_syncs:
                    if _iv(ps.get("pet_id")) == uid and ps.get("energy_result") is not None:
                        energy_after = _iv(ps.get("energy_result"))
                if side and sid:
                    ev_sc: dict[str, Any] = {
                        "kind": "skill_cast", "side": side, "slot": slot,
                        "skill_id": sid, "energy_after": energy_after,
                        "is_preplay": is_preplay, "perform_type": perform_type,
                        "is_interupt": is_interupt,
                    }
                    if actual_cost is not None:
                        ev_sc["actual_cost_energy"] = actual_cost
                    evs.append(ev_sc)

            # 2) Buff 变化 (BPT_BUFF_CHANGE = 2)
            elif ptype == 2 and isinstance(info.get("buff_change"), dict):
                bc = info["buff_change"]
                uid = _iv(bc.get("target_id")) or _iv(bc.get("caster_id"))
                side, slot = self._resolve_unit(uid)
                bid = _iv(bc.get("buff_id"))
                btype = _iv(bc.get("type"))  # 1=ADD, 2=CHANGE, 3=REMOVE
                binfo = bc.get("buff_info") if isinstance(bc.get("buff_info"), dict) else {}
                stack = _iv(binfo.get("stack"))
                if stack is None:
                    for ps in pet_syncs:
                        if (_iv(ps.get("pet_id")) == uid and _iv(ps.get("buff_id")) == bid
                                and ps.get("buff_stack_result") is not None):
                            stack = _iv(ps.get("buff_stack_result"))
                            break
                if side and bid:
                    if binfo.get("is_hidden") and btype in (1, 2):
                        continue
                    signs = [_iv(x) for x in _as_list(binfo.get("group_sign"))]
                    is_area = 26 in signs
                    if btype == 3 or (stack is not None and stack <= 0):
                        evs.append({"kind": "effect_remove", "side": side, "slot": slot, "effect_id": bid})
                    elif btype in (1, 2):
                        ev_b = {"kind": "effect_apply", "side": side, "slot": slot,
                                "effect_id": bid, "stack": stack, "change_type": btype}
                        if is_area:
                            ev_b["is_area"] = True
                        evs.append(ev_b)

            # 3) 伤害 (BPT_DAMAGE = 4)
            elif ptype == 4 and isinstance(info.get("damage_info"), dict):
                di = info["damage_info"]
                tid = _iv(di.get("target_id"))
                cid = _iv(di.get("caster_id"))
                tside, tslot = self._resolve_unit(tid)
                sid = _norm_skill_id(di.get("source_id"))
                is_crit = bool(di.get("is_critical"))
                has_shield = bool(di.get("has_shield"))
                execution = bool(di.get("execution"))
                dam_type = _iv(di.get("dam_type"))
                dmg_val, orig_dmg, dmg_change, hp_after, shield_after = None, None, None, None, None
                for ps in pet_syncs:
                    if tid is None or _iv(ps.get("pet_id")) == tid:
                        if ps.get("damage_result") is not None:
                            dmg_val = _iv(ps.get("damage_result"))
                        if ps.get("original_damage") is not None:
                            orig_dmg = _iv(ps.get("original_damage"))
                            if dmg_val is None:
                                dmg_val = orig_dmg
                        if ps.get("damage_change") is not None:
                            dmg_change = _iv(ps.get("damage_change"))
                        if ps.get("hp_result") is not None:
                            hp_after = _iv(ps.get("hp_result"))
                        if ps.get("shield_result") is not None:
                            shield_after = _iv(ps.get("shield_result"))
                is_miss = (di.get("is_hit") is False and (dmg_val is None or dmg_val == 0))
                if tside and (dmg_val is not None or hp_after is not None or shield_after is not None):
                    cside, cslot = self._resolve_unit(cid)
                    evs.append({"kind": "damage", "target_side": tside, "target_slot": tslot,
                                "attacker_side": cside, "attacker_slot": cslot,
                                "damage": dmg_val, "original_damage": orig_dmg,
                                "damage_change": dmg_change, "hp_after": hp_after,
                                "shield_after": shield_after, "skill_id": sid,
                                "is_critical": is_crit, "has_shield": has_shield,
                                "execution": execution, "is_miss": is_miss, "dam_type": dam_type})

            # 4) 击倒 (BPT_DEATH = 7)：区分 dead_type（3=BLOW_AWAY 吹飞并非阵亡）
            elif ptype == 7 and isinstance(info.get("dead_info"), dict):
                dd = info["dead_info"]
                tid = _iv(dd.get("target_id")) or _iv(dd.get("caster_id"))
                side, slot = self._resolve_unit(tid)
                dead_type = _iv(dd.get("dead_type")) or 0
                if side:
                    evs.append({"kind": "defeat", "side": side, "slot": slot, "dead_type": dead_type})

            # 4b) 复活 (BPT_REVIVE = 8)
            elif ptype == 8 and isinstance(info.get("revive_info"), dict):
                ri = info["revive_info"]
                bp = ri.get("pet") if isinstance(ri.get("pet"), dict) else None
                role_uin = _iv(ri.get("uin"))
                if bp:
                    ev = self._ensure_pet_state(bp, role_uin=role_uin, active=False)
                    if ev:
                        ev["revive"] = True
                        evs.append(ev)

            # 4c) 局内进化 / 形态变化 (BPT_PET_EVOLUTION = 20)
            elif ptype == 20 and isinstance(info.get("pet_evolution"), dict):
                pe = info["pet_evolution"]
                uid = _iv(pe.get("pet_id"))
                bp = pe.get("pet_info") if isinstance(pe.get("pet_info"), dict) else None
                side, _ = self._resolve_unit(uid)
                if bp:
                    ev = self._ensure_pet_state(bp, side_hint=side, uid_hint=uid, active=False, is_evolve=True)
                    if ev:
                        ev["evolve"] = True
                        ev["refresh_skills"] = True
                        evs.append(ev)

            # 4d) 天气变化 (BPT_WEATHER_CHANGE = 22)
            elif ptype == 22 and isinstance(info.get("weather_change"), dict):
                wc = info["weather_change"]
                wid = _iv(wc.get("weather_id"))
                exp = _iv(wc.get("weather_expire_round")) or 0
                if wid is not None:
                    evs.append({"kind": "weather_change", "weather_id": wid, "expire_round": exp})

            # 4e) 连击 / 派生技能 (BPT_COMBO_SKILL = 30)
            elif ptype == 30 and isinstance(info.get("combo_skill_cast"), dict):
                cc = info["combo_skill_cast"]
                uid = _iv(cc.get("caster_id"))
                side, slot = self._resolve_unit(uid)
                sid = _norm_skill_id(cc.get("skill_id"))
                perform_type = _iv(cc.get("type"))
                energy_after = None
                for ps in pet_syncs:
                    if _iv(ps.get("pet_id")) == uid and ps.get("energy_result") is not None:
                        energy_after = _iv(ps.get("energy_result"))
                if side and sid:
                    evs.append({"kind": "skill_cast", "side": side, "slot": slot,
                                "skill_id": sid, "energy_after": energy_after,
                                "is_preplay": is_preplay, "is_combo": True,
                                "perform_type": perform_type})

            # 4f) 数据增量更新 (BPT_DATA_UPDATE = 35)
            elif ptype == 35 and isinstance(info.get("data_update"), dict):
                du = info["data_update"]
                role_uin = _iv(du.get("uin"))
                bp = du.get("pet") if isinstance(du.get("pet"), dict) else None
                if bp:
                    ev = self._ensure_pet_state(bp, role_uin=role_uin, active=False)
                    if ev:
                        ev["refresh_skills"] = True
                        evs.append(ev)
                battler = du.get("battler") if isinstance(du.get("battler"), dict) else None
                if battler:
                    b_uin = role_uin or _iv((battler.get("base") or {}).get("role_uin"))
                    for bpet in _as_list(battler.get("pets")):
                        if isinstance(bpet, dict):
                            ev = self._ensure_pet_state(bpet, role_uin=b_uin, active=False)
                            if ev:
                                ev["refresh_skills"] = True
                                evs.append(ev)
                psk = du.get("pet_skill") if isinstance(du.get("pet_skill"), dict) else None
                if psk:
                    uid = _iv(psk.get("pet_id"))
                    side, slot = self._resolve_unit(uid)
                    sk_list = _extract_active_skills(psk.get("skills"))
                    if side and slot is not None and sk_list:
                        evs.append({"kind": "skills_update", "side": side, "slot": slot, "skills": sk_list[:4]})

            # 4g) 技能槽位顺序变更 (BPT_SKILL_POS_CHANGE = 38)
            elif ptype == 38 and isinstance(info.get("skill_pos_change"), dict):
                spc = info["skill_pos_change"]
                uid = _iv(spc.get("pet_id"))
                side, slot = self._resolve_unit(uid)
                moves = []
                for pi in _as_list(spc.get("skill_pos_infos")):
                    if isinstance(pi, dict):
                        sid = _norm_skill_id(pi.get("skill_id"))
                        old_p = _iv(pi.get("old_pos"))
                        new_p = _iv(pi.get("new_pos"))
                        if sid or (old_p is not None and new_p is not None):
                            moves.append({"skill_id": sid, "old_pos": old_p, "new_pos": new_p})
                if side and slot is not None and moves:
                    evs.append({"kind": "skill_pos_change", "side": side, "slot": slot, "moves": moves})

            # 5) 换宠 (BPT_CHANGE_PET = 13)
            elif ptype == 13 and isinstance(info.get("change_pet"), dict):
                cp = info["change_pet"]
                new_uid = _pos_iv(cp.get("battle_pet_id"))
                old_uid = _pos_iv(cp.get("rest_pet_id"))
                role_uin = _iv(cp.get("player_id"))
                side, slot = self._lookup_unit(new_uid)
                old_side, old_slot = self._lookup_unit(old_uid)
                side_hint = side or old_side or self._side_from_uin(role_uin)
                bp = cp.get("battle_pet_info") if isinstance(cp.get("battle_pet_info"), dict) else None
                if bp:
                    excl = old_slot if (old_slot is not None and old_side == side_hint) else None
                    ev = self._ensure_pet_state(
                        bp, side_hint=side_hint, uid_hint=new_uid, role_uin=role_uin,
                        active=True, exclude_slot=excl,
                    )
                    if ev:
                        if old_slot is not None and old_side == ev["side"] and old_slot != ev["slot"]:
                            ev["rest_slot"] = old_slot
                        evs.append(ev)
                elif side_hint and slot is not None:
                    sw = {"kind": "switch", "side": side_hint, "slot": slot}
                    if old_slot is not None and old_side == side_hint and old_slot != slot:
                        sw["rest_slot"] = old_slot
                    evs.append(sw)

            # 5b) 倒下后补宠上场 (BPT_SUPPLY_PET = 37)
            elif ptype == 37 and isinstance(info.get("supply_pet"), dict):
                sp = info["supply_pet"]
                role_uin = _iv(sp.get("player_id"))
                side_hint = self._side_from_uin(role_uin)
                for item in _as_list(sp.get("pet_infos")):
                    if not isinstance(item, dict):
                        continue
                    uid = _iv(item.get("pet_id"))
                    bp = item.get("pet_info") if isinstance(item.get("pet_info"), dict) else None
                    if bp:
                        ev = self._ensure_pet_state(bp, side_hint=side_hint, uid_hint=uid, role_uin=role_uin, active=True)
                        if ev:
                            evs.append(ev)
                    else:
                        side, slot = self._lookup_unit(uid)
                        if side and slot is not None:
                            evs.append({"kind": "switch", "side": side, "slot": slot})

            # 6) 通用血量/能量/护盾/临时等级/能量上限同步
            for ps in pet_syncs:
                pid = _iv(ps.get("pet_id"))
                side, slot = self._resolve_unit(pid)
                if not side or slot is None:
                    continue
                temp_lv = _iv(ps.get("temp_level"))
                if temp_lv is not None and temp_lv > 0:
                    evs.append({"kind": "level_change", "side": side, "slot": slot, "level": temp_lv})
                max_en = _iv(ps.get("max_energy"))
                if max_en is not None and max_en > 0:
                    evs.append({"kind": "energy_sync", "side": side, "slot": slot, "max_energy": max_en})
                if ptype not in (1, 4, 30):
                    hp_r = _iv(ps.get("hp_result")) if ps.get("hp_result") is not None else None
                    en_r = _iv(ps.get("energy_result")) if ps.get("energy_result") is not None else None
                    sh_r = _iv(ps.get("shield_result")) if ps.get("shield_result") is not None else None
                    if hp_r is not None or en_r is not None or sh_r is not None:
                        ev_s: dict[str, Any] = {"kind": "pet_state", "side": side, "slot": slot}
                        if hp_r is not None:
                            ev_s["current_hp"] = hp_r
                        if en_r is not None:
                            ev_s["energy"] = en_r
                        if sh_r is not None:
                            ev_s["shield"] = sh_r
                        evs.append(ev_s)

            # 7) 同步完整宠物状态（若 sync_data.pet_info 出现新宠或更新）
            for bp in _as_list(sync.get("pet_info")):
                if not isinstance(bp, dict):
                    continue
                ev = self._ensure_pet_state(bp, active=False)
                if ev:
                    evs.append(ev)

            # 8) 技能动态变更同步 (sync_data.skill_change_sync_info)
            for scs in _as_list(sync.get("skill_change_sync_info")):
                if not isinstance(scs, dict):
                    continue
                pid = _iv(scs.get("pet_id"))
                side, slot = self._resolve_unit(pid)
                sdata = scs.get("skill_data") if isinstance(scs.get("skill_data"), dict) else {}
                sp_energy_skill = _iv(sdata.get("sp_energy_skill")) or 0
                if sp_energy_skill != 0:
                    continue  # 额外愿力大招槽不同步到常规 4 技能槽
                new_sid = _norm_skill_id(sdata.get("skill_id") or sdata.get("id") or scs.get("skill_id"))
                old_sid = _norm_skill_id(sdata.get("original_skill_id") or sdata.get("change_src_skill"))
                pos = _iv(sdata.get("pos"))
                if side and slot is not None and new_sid:
                    evs.append({"kind": "skill_replace", "side": side, "slot": slot,
                                "new_skill_id": new_sid, "old_skill_id": old_sid, "pos": pos,
                                "sp_energy_skill": sp_energy_skill})

        return evs

    def _creature_legacy(self, w: dict) -> dict:
        skills = [d.get("skill_id") for d in (w.get("dynamic_skills") or []) if d.get("skill_id")]
        return {"pet_id": w.get("pet_id"), "name": w.get("name"), "level": w.get("level"), "slot": w.get("slot"),
                "types": w.get("types") or [], "max_hp": w.get("battle_max_hp"), "current_hp": w.get("current_hp"),
                "stats": w.get("battle_stats") or [], "skills": skills[:4]}

    def convert(self, kind: str, obj: dict, decoded: dict | None = None, opcode: int | None = None) -> list[dict]:
        d = obj.get("detail") if isinstance(obj, dict) else None

        if kind == "roster_init":
            meta = (obj.get("metadata") or {}).get("player") if isinstance(obj, dict) else None
            if isinstance(meta, dict) and _iv(meta.get("user_id")):
                self.my_uin = _iv(meta.get("user_id"))
            self.my_pet_ids = {c.get("pet_id") for c in (obj.get("creatures") or []) if c.get("pet_id")}
            return []

        # ---- 0x1316 进场：优先完整 Schema 解码 ----
        if kind == "battle_enter" or opcode == 0x1316:
            if isinstance(decoded, dict) and isinstance(decoded.get("init_info"), dict):
                return self._from_enter_decoded(decoded)
            if isinstance(d, dict):
                self.reset_battle()
                my, en = [], []
                for w in (d.get("wrappers") or []):
                    c = self._creature_legacy(w)
                    is_mine = (w.get("pet_id") in self.my_pet_ids) if self.my_pet_ids else bool(c["stats"])
                    if not is_mine:
                        c["skills"] = []
                    (my if is_mine else en).append(c)
                if my or en:
                    return [{"kind": "battle_enter", "my": my, "enemy": en, "round": d.get("round"),
                             "weather": d.get("weather_id") or ""}]
            return []

        # ---- 0x131A 回合开始（可能附带 perform_cmd） ----
        if kind == "round_start" or opcode == 0x131A:
            evs: list[dict] = []
            if isinstance(decoded, dict):
                si = decoded.get("state_info") if isinstance(decoded.get("state_info"), dict) else {}
                rnd = _iv(si.get("round"))
                rkey = (_iv(si.get("battle_id")), rnd, _iv(decoded.get("state_type")))
                if rnd is not None and rkey != self._last_round_key:
                    self._last_round_key = rkey
                    evs.append({"kind": "round_start", "round": rnd})
                if isinstance(decoded.get("perform_cmd"), dict):
                    evs.extend(self._from_perform_cmd(decoded["perform_cmd"], opcode=opcode or 0x131A))
                return evs
            if isinstance(d, dict):
                evs.append({"kind": "round_start", "round": d.get("round")})
            return evs

        # ---- 0x132C / 0x132D 战斗结束 / 强制结束 ----
        if kind == "battle_finish" or opcode in (0x132C, 0x132D):
            if opcode == 0x132D:
                return [{"kind": "battle_finish", "result": "强制结束"}]
            r = None
            if isinstance(d, dict):
                r = d.get("result_name")
            if not r and isinstance(decoded, dict):
                settle = decoded.get("settle_info") if isinstance(decoded.get("settle_info"), dict) else {}
                r = _ename(settle.get("result"))
            return [{"kind": "battle_finish", "result": RESULT_TEXT.get(r, r)}]

        # ---- 0x1324 / 0x13FC / 0x13F3 / 0x13F4 战斗行动结算 ----
        if kind in ("action_resolve", "pvp_perform", "preplay", "special_refresh") or opcode in (0x1324, 0x13FC, 0x13F3, 0x13F4):
            if isinstance(decoded, dict) and isinstance(decoded.get("perform_cmd"), dict):
                is_pre = (kind == "preplay" or opcode == 0x13F3)
                return self._from_perform_cmd(decoded["perform_cmd"], opcode=opcode, is_preplay=is_pre)
            if isinstance(d, dict) and d.get("entries"):
                return self._perform_legacy(d)
            return []

        # ---- 0x130C 服务端指令确认 ----
        if kind == "server_action_ack" and isinstance(d, dict):
            evs = []
            for w in (d.get("state_wrappers") or []):
                side = "my" if w.get("pet_id") in self.my_pet_ids else ("enemy" if self.my_pet_ids else None)
                if side and w.get("pet_id"):
                    evs.append({"kind": "pet_state", "side": side, "pet_id": w.get("pet_id"), "slot": w.get("slot"),
                                "current_hp": w.get("current_hp"), "max_hp": w.get("battle_max_hp")})
            return evs

        return []

    def _perform_legacy(self, d: dict) -> list[dict]:
        evs = []
        for i, e in enumerate(d.get("entries") or []):
            key = ("legacy", d.get("packet_state"), d.get("packet_phase"), d.get("packet_index"), i, e.get("event_ordinal"), e.get("type"))
            if key in self._seen:
                continue
            self._seen.add(key)
            k = e.get("kind")
            if k == "skill_cast" and e.get("skill_id"):
                s, slot = self._resolve_unit(e.get("actor_side"))
                if s:
                    evs.append({"kind": "skill_cast", "side": s, "slot": slot, "skill_id": e["skill_id"], "energy_after": e.get("energy_after")})
            elif k == "damage":
                t, tslot = self._resolve_unit(e.get("target_side") or e.get("damage_target_side"))
                if t:
                    evs.append({"kind": "damage", "target_side": t, "target_slot": tslot, "damage": e.get("damage"),
                                "hp_after": e.get("target_hp_after"), "skill_id": e.get("skill_id")})
            elif k == "effect_apply" and e.get("effect_id"):
                s, slot = self._resolve_unit(e.get("target_side") or e.get("actor_side"))
                if s:
                    evs.append({"kind": "effect_apply", "side": s, "slot": slot, "effect_id": e["effect_id"]})
            elif k == "defeat":
                s, slot = self._resolve_unit(e.get("target_side") or e.get("actor_side"))
                if s:
                    evs.append({"kind": "defeat", "side": s, "slot": slot})
        return evs


class _Listener:
    """挂到 RkppAnalyzer.analysis_listener 上。"""

    def __init__(self, service: "CaptureService"):
        self.service = service

    def handle(self, row_index, row, parsed_info):
        kind = parsed_info.get("summary_kind")
        obj = parsed_info.get("summary_obj") or {}
        record = parsed_info.get("record") or {}
        decoded = record.get("_decoded") if isinstance(record, dict) else None
        opcode = record.get("opcode") if isinstance(record, dict) else None
        if kind == "tgcp_control":
            if obj.get("session_key_hex"):
                self.service._status("已获取会话密钥")
            return
        evs = self.service.converter.convert(kind, obj, decoded=decoded, opcode=opcode)
        if evs or opcode in (0x1316, 0x131A, 0x1324, 0x13FC, 0x13F3, 0x13F4, 0x132C, 0x132D):
            op_hex = f"0x{int(opcode):04X}" if isinstance(opcode, int) else str(opcode)
            brief = []
            for e in evs[:6]:
                if e["kind"] in ("pet_state", "switch"):
                    brief.append(f"{e['kind']}:{e.get('side')}[{e.get('slot')}]/{e.get('unit_id') or e.get('pet_id')}{'*' if e.get('active') else ''}")
                else:
                    brief.append(e["kind"])
            self.service.logger.log(
                f"[battle] op={op_hex} kind={kind} decoded={isinstance(decoded, dict)} evs={len(evs)} {brief}")
        for ev in evs:
            self.service._emit(ev)


class _Logger:
    def __init__(self):
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        self._lg = logging.getLogger("roco_capture")
        if not self._lg.handlers:
            h = logging.handlers.RotatingFileHandler(LOG_PATH, maxBytes=2 * 1024 * 1024, backupCount=1, encoding="utf-8")
            h.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
            self._lg.addHandler(h)
            self._lg.setLevel(logging.INFO)

    def log(self, msg: str):
        self._lg.info(msg)


class CaptureService:
    """后台抓包服务。回调在后台线程触发，UI 侧需用信号转发。"""

    def __init__(self, on_event: Callable[[dict], None], on_status: Callable[[str], None] | None = None):
        self.on_event = on_event
        self.on_status = on_status or (lambda s: None)
        self.converter = EventConverter()
        self._sniffers: list = []
        self._worker = None
        self._analyzer = None
        self._rk = None
        self.logger = _Logger()

    def _status(self, text: str):
        self.logger.log("[status] " + text)
        try:
            self.on_status(text)
        except Exception:
            pass

    def _emit(self, ev: dict):
        try:
            self.on_event(ev)
        except Exception as exc:
            self.logger.log(f"[emit_error] {exc}")

    def _load_rkpp(self):
        if self._rk is not None:
            return self._rk
        if str(RKPP_DIR) not in sys.path:
            sys.path.insert(0, str(RKPP_DIR))
        import rkpp_analyzer  # noqa: WPS433
        import rkpp_network
        self._rk = {"analyzer": rkpp_analyzer, "network": rkpp_network}
        return self._rk

    def _make_analyzer(self, port: int, key: bytes | None):
        rk = self._load_rkpp()
        KEY_DIR.mkdir(parents=True, exist_ok=True)
        if key is None:
            key = rk["network"].load_latest_key(KEY_DIR)
        self._analyzer = rk["analyzer"].RkppAnalyzer(
            port=port, logger=self.logger, writer=None, key_file=KEY_DIR / "session.key", csv_sink=None,
            preset_key=key, stop_after_key=False, key_store_dir=KEY_DIR, analysis_listener=_Listener(self))
        return self._analyzer

    def list_interfaces(self) -> list:
        return self._load_rkpp()["network"].iter_ifaces()

    def start_live(self, iface: str | None = None, port: int = 8195) -> None:
        self.stop()
        from scapy.all import AsyncSniffer  # noqa: WPS433
        rk = self._load_rkpp()["network"]
        analyzer = self._make_analyzer(port, None)
        self._worker = _PacketWorker(analyzer, self.logger)
        self._worker.start()
        targets = rk.capture_iface_candidates(iface) if iface is None else [iface]
        for name in targets:
            sn = self._open(AsyncSniffer, rk, name, port)
            if sn:
                self._sniffers.append(sn)
        if not self._sniffers:
            self._status("抓包启动失败：请以管理员运行并确认已安装 Npcap")
            return
        self._status(f"监听中 ({len(self._sniffers)} 个网卡, 端口 {port})")

    def _open(self, AsyncSniffer, rk, iface, port):
        for bpf in (f"tcp port {port}", None):
            try:
                sn = AsyncSniffer(iface=iface, store=False, prn=self._worker.submit, filter=bpf,
                                  lfilter=lambda p: rk.packet_has_target_port(p, port))
                sn.start()
                return sn
            except Exception as exc:
                self.logger.log(f"[iface] {iface} bpf={bpf} failed: {exc}")
        return None

    def start_pcap(self, path: str, key: bytes | None = None, port: int = 8195) -> None:
        self.stop()
        analyzer = self._make_analyzer(port, key)
        from scapy.all import PcapReader  # noqa: WPS433

        def run():
            self._status("回放 pcap …")
            n = 0
            try:
                with PcapReader(path) as r:
                    for pkt in r:
                        analyzer.process_packet(pkt, n)
                        n += 1
            except Exception as exc:
                self._status(f"pcap 回放失败: {exc}")
                return
            self._status(f"pcap 回放结束（{n} 包）")

        threading.Thread(target=run, daemon=True, name="pcap_replay").start()

    def stop(self) -> None:
        for sn in self._sniffers:
            try:
                sn.stop(join=False)
            except Exception:
                pass
        self._sniffers.clear()
        if self._worker:
            self._worker.close()
            self._worker = None


class _PacketWorker:
    def __init__(self, analyzer, logger):
        self.analyzer, self.logger = analyzer, logger
        self.q: queue.Queue = queue.Queue(maxsize=2048)
        self._stop = object()
        self.t = threading.Thread(target=self._run, daemon=True, name="roco_packet_worker")

    def start(self):
        self.t.start()

    def submit(self, pkt):
        try:
            self.q.put_nowait(pkt)
        except queue.Full:
            pass

    def close(self):
        try:
            self.q.put_nowait(self._stop)
        except queue.Full:
            pass

    def _run(self):
        while True:
            item = self.q.get()
            if item is self._stop:
                return
            try:
                self.analyzer.process_packet(item, None)
            except Exception as exc:
                self.logger.log(f"[worker_error] {exc}")
