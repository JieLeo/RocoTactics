"""数据更新模块测试（全部操作在临时副本上进行，不改动真实数据库）。"""
import io
import json
import shutil
import sqlite3
import struct
from pathlib import Path

import msgpack
import pytest

from core import bin_decoder, paths, updater
from core.database import DB_PATH, RocoDatabase


def _copy_db(tmp_path: Path) -> Path:
    dst = tmp_path / "test.sqlite"
    shutil.copy2(DB_PATH, dst)
    return dst


def _copy_rkpp_db(tmp_path: Path) -> Path:
    dst = tmp_path / "test_rkpp.sqlite"
    shutil.copy2(paths.rkpp_db_path(), dst)
    return dst


def _make_loc_bytes(strings: list[str]) -> bytes:
    """构造最小合法 BinLocalize .bytes 文件（magic + constants section + constants table + 28B footer）。"""
    buf = bytearray(struct.pack("<I", bin_decoder.MAGIC))
    const_section_off = len(buf)
    table_entries = []
    for i, s in enumerate(strings):
        raw = s.encode("utf-8")
        off = len(buf)
        buf.extend(raw)
        table_entries.append((i, len(raw), off))
    const_section_len = len(buf) - const_section_off
    const_table_off = len(buf)
    for idx, length, off in table_entries:
        buf.extend(struct.pack("<Iiq", idx, length, off))
    # BinLocalize footer (28 bytes): const_table_off(q), const_table_cnt(i), const_sec_off(q), const_sec_len(q)
    buf.extend(struct.pack("<qiqq", const_table_off, len(table_entries), const_section_off, const_section_len))
    return bytes(buf)


def _make_compressed_bin(rows_raw: list[bytes], const_blobs: list[bytes] | None = None) -> bytes:
    """构造最小合法 BinDataCompressed .bytes 文件。"""
    const_blobs = const_blobs or []
    buf = bytearray(struct.pack("<I", bin_decoder.MAGIC))

    data_sec_off = len(buf)
    data_table = []
    for i, r in enumerate(rows_raw):
        off = len(buf)
        buf.extend(r)
        data_table.append((i, len(r), off))
    data_sec_len = len(buf) - data_sec_off

    const_sec_off = len(buf)
    const_table = []
    for i, c in enumerate(const_blobs):
        off = len(buf)
        buf.extend(c)
        const_table.append((i, len(c), off))
    const_sec_len = len(buf) - const_sec_off

    data_table_off = len(buf)
    for idx, length, off in data_table:
        buf.extend(struct.pack("<Iiq", idx, length, off))

    const_table_off = len(buf)
    for idx, length, off in const_table:
        buf.extend(struct.pack("<Iiq", idx, length, off))

    # BinDataCompressed footer (68 bytes)
    buf.extend(struct.pack(
        "<qqiqqiqiqq",
        data_sec_off, data_sec_len, len(data_table), 0,
        data_table_off, len(data_table),
        const_table_off, len(const_table),
        const_sec_off, const_sec_len,
    ))
    return bytes(buf)


def test_bin_decoder_roundtrip(tmp_path):
    bin_root = tmp_path / "NRC" / "Content" / "ScriptC" / "Data" / "Bin"
    (bin_root / "BinConf").mkdir(parents=True)
    (bin_root / "BinDataCompressed").mkdir(parents=True)
    (bin_root / "BinLocalize" / "dev_CN").mkdir(parents=True)

    schema = {
        "UniqueKey": "id",
        "Properties": [
            {"Name": "id", "Type": "EUint32"},
            {"Name": "name", "Type": "ELocalizedString"},
            {"Name": "hp_max_race", "Type": "EInt32"},
            {"Name": "unit_type", "Type": "EInt32", "DynamicArray": True, "Size": 4},
        ],
    }
    (bin_root / "BinConf" / "PETBASE_CONF.non").write_text(json.dumps(schema), encoding="utf-8")
    (bin_root / "BinLocalize" / "dev_CN" / "PETBASE_CONF.bytes").write_bytes(_make_loc_bytes(["新版本精灵"]))

    # flags = 0b11110000 (all 4 fields present), id=99001, loc_idx=1, hp=120, array_const_idx=1
    row_bytes = struct.pack("<BIiii", 0xF0, 99001, 1, 120, 1)
    arr_blob = struct.pack("<ii", 4, 15)  # 火 + 翼
    (bin_root / "BinDataCompressed" / "PETBASE_CONF.bytes").write_bytes(
        _make_compressed_bin([row_bytes], [arr_blob])
    )

    assert bin_decoder.locate_bin_root(tmp_path) == bin_root
    rows = bin_decoder.decode_bin_table(bin_root, "PETBASE_CONF")
    assert rows["99001"]["name"] == "新版本精灵"
    assert rows["99001"]["hp_max_race"] == 120
    assert rows["99001"]["unit_type"] == [4, 15]


def test_resolve_paks_path(tmp_path):
    paks_dir = tmp_path / "GameRoot" / "Win64" / "NRC" / "Content" / "Paks"
    paks_dir.mkdir(parents=True)
    pak_file = paks_dir / "NRC-Windows.pak"
    pak_file.write_bytes(b"PAK")
    apk_file = tmp_path / "rocom.apk"
    apk_file.write_bytes(b"APK")

    assert updater.resolve_paks_path(paks_dir) == paks_dir.resolve()
    assert updater.resolve_paks_path(tmp_path / "GameRoot") == paks_dir.resolve()
    assert updater.resolve_paks_path(f'"{pak_file}"') == paks_dir.resolve()
    assert updater.resolve_paks_path(apk_file) == apk_file.resolve()

    with pytest.raises(ValueError):
        updater.resolve_paks_path("")
    with pytest.raises(FileNotFoundError):
        updater.resolve_paks_path(tmp_path / "nonexistent")


def test_derive_buff_mods():
    bb = {
        "101": {"id": 101, "buffbase_param": [{"params": [29]}, {"params": [0]}, {"params": [1000]}]},
        "102": {"id": 102, "buffbase_param": [{"params": [34]}, {"params": [0]}, {"params": [1500]}]},
        "103": {"id": 103, "buffbase_param": [{"params": [6]}, {"params": [1]}, {"params": [2000]}]},
        "104": {"id": 104, "buffbase_param": [
            {"params": [0]}, {"params": [0]}, {"params": [0]}, {"params": [0]},
            {"params": [2]}, {"params": [25]},
        ]},
    }
    derived = updater.derive_buff_mods({"buff_base_ids": [101, 101, 102, 103, 104]}, bb)
    assert derived == {"phyAtkPercent": 20, "magAtkPercent": -15, "speedPercent": 20, "flatPowerBonus": 25}
    # 最新 BUFFBASE_CONF 推导优先覆盖陈旧数值，同时保留不可推导的人工扩展键（如 comboDelta）
    kept = updater.derive_buff_mods(
        {"buff_base_ids": [101]}, bb, existing_mods={"phyAtkPercent": 99, "comboDelta": 1}
    )
    assert kept == {"phyAtkPercent": 10, "comboDelta": 1}
    # 若新表无推导结果，回退保留已有人工校对值
    assert updater.derive_buff_mods({"buff_base_ids": []}, bb, existing_mods={"comboFixed": 2}) == {"comboFixed": 2}
    # classify_buff_flags 正确区分 is_clean_when_rest == 1（离场清）、2（仅死亡清，切宠保留）与 BGS_AREA(26)
    assert updater.classify_buff_flags({"is_clean_when_rest": 1, "buff_groupsigns": [0]}) == (1, 0)
    assert updater.classify_buff_flags({"is_clean_when_rest": 2, "buff_groupsigns": [0]}) == (0, 0)
    assert updater.classify_buff_flags({"is_clean_when_rest": 1, "buff_groupsigns": [26]}) == (0, 1)
    # 非 order=1 / order=23 的无关 buffbase 不得误解析为威力/速度（防止 21500040 order=150 类误解析）
    bb_non_power = {
        "2150004": {
            "id": 2150004, "buffbase_order": 150,
            "buffbase_param": [{"params": [0]}, {"params": [1]}, {"params": [0]}, {"params": [0]}, {"params": [1]}, {"params": [1004053]}],
        },
        "2800051": {
            "id": 2800051, "buffbase_order": 113,
            "buffbase_param": [{"params": [6]}, {"params": [28810042]}, {"params": [0]}],
        },
    }
    assert updater.derive_buff_mods({"buff_base_ids": [2150004, 2800051]}, bb_non_power) == {}
    # 确认线上库新旧 Buff 推导与生命周期分类均精确同步
    real_db = RocoDatabase()
    assert real_db.buff_mods(21500040) == {} and real_db.buff_mods(20930080) == {}
    assert real_db.buff_mods(20011523) == {"phyAtkPercent": 40, "magAtkPercent": 40}
    assert real_db.buff_scope(20011523) == "persist"
    assert real_db.buff_mods(20230571) == {"powerPercent": 15, "allowedMoveTypes": ["地"]}
    assert real_db.buff_mods(20230570) == {"powerPercentByType": {"地": 15, "机械": 10}}
    assert real_db.buff_mods(20111890) == {"damageTakenPercent": -20, "allowedMoveTypes": ["普通"]}
    assert real_db.buff_scope(20111890) == "persist"
    assert real_db.buff_mods(20111650) == {}  # 光度-I（能耗条件减伤）不得误判为无条件 -50%
    assert real_db.buff_mods(20520241) == {"powerPercent": 10}
    assert real_db.buff_mods(20642540) == {"ignoreResist": True}
    assert real_db.buff_mods(20010046).get("priorityDelta") == 1


def test_build_proto_schema_from_embedded_all_pb():
    conn = sqlite3.connect(str(paths.rkpp_db_path()))
    try:
        pb_bytes = bytes(conn.execute("SELECT data FROM blob_store WHERE name='all.pb'").fetchone()[0])
    finally:
        conn.close()
    built = updater.build_proto_schema_from_fds(pb_bytes)
    ps = built["proto_schema"]
    assert len(ps["messages"]) > 3000
    assert len(ps["enums"]) > 900
    assert "ZoneLoginRsp" in ps["messages"]
    assert "BattleDeadInfo.DeadType" in ps["enums"]
    assert "SkillPosInfo.PosChangeType" in ps["enums"]
    assert "BattleBloodPetSkill.SkillInfo" in ps["messages"]
    assert ps["messages"]["BattleDeadInfo"]["fields"]["3"]["type"] == "BattleDeadInfo.DeadType"
    assert ps["messages"]["ZoneLoginRsp"]["fields"]["1"]["name"] == "ret_info"
    assert ps["messages"]["ZoneLoginRsp"]["fields"]["1"]["message"] is True
    assert len(built["zone_opcodes"]) > 1000


def test_import_parsed_dir_updates_lite_and_rkpp(tmp_path):
    dbp = _copy_db(tmp_path)
    rkpp_p = _copy_rkpp_db(tmp_path)

    bin_comp = tmp_path / "NRC" / "Content" / "ScriptC" / "Data" / "Bin" / "BinDataCompressed"
    pb_dir = tmp_path / "NRC" / "Content" / "ScriptC" / "Data" / "PB"
    bin_comp.mkdir(parents=True)
    pb_dir.mkdir(parents=True)

    # 写入预解码 JSON（模拟 NrcUnpack + bin2json / 内存解码产物）
    (bin_comp / "PETBASE_CONF.json").write_text(json.dumps({"RocoDataRows": {
        "99002": {
            "id": 99002, "name": "星穹测试宠", "unit_type": [4, 15], "max_energy": 10, "pet_feature": 200124,
            "level_skill_conf_id": 99002,
            "hp_max_race": 110, "phy_attack_race": 120, "spe_attack_race": 80,
            "phy_defence_race": 90, "spe_defence_race": 85, "speed_race": 130,
        }
    }}, ensure_ascii=False), encoding="utf-8")
    (bin_comp / "LEVEL_SKILL_CONF.json").write_text(json.dumps({"RocoDataRows": {
        "99002": {"id": 99002, "level": [{"level_point": 1, "param": 7999001}]}
    }}, ensure_ascii=False), encoding="utf-8")
    (bin_comp / "SKILL_CONF.json").write_text(json.dumps({"RocoDataRows": {
        "7999001": {
            "id": 7999001, "name": "星穹烈焰", "skill_dam_type": 4, "damage_type": 2,
            "dam_para": [110], "energy_cost": [3], "skill_priority": 1, "desc": "<color>高威力测试技能</color>",
        }
    }}, ensure_ascii=False), encoding="utf-8")
    (bin_comp / "BUFFBASE_CONF.json").write_text(json.dumps({"RocoDataRows": {
        "990001": {"id": 990001, "editor_name": "物攻+20%", "buffbase_param": [{"params": [29]}, {"params": [0]}, {"params": [2000]}]}
    }}, ensure_ascii=False), encoding="utf-8")
    (bin_comp / "BUFF_CONF.json").write_text(json.dumps({"RocoDataRows": {
        "9900010": {"id": 9900010, "name": "星穹强化", "desc": "物攻+20%", "buff_base_ids": [990001]}
    }}, ensure_ascii=False), encoding="utf-8")

    # 拷贝真实 all.pb 用于测试协议库同步
    conn = sqlite3.connect(str(rkpp_p))
    pb_bytes = bytes(conn.execute("SELECT data FROM blob_store WHERE name='all.pb'").fetchone()[0])
    conn.close()
    (pb_dir / "all.pb").write_bytes(pb_bytes)

    res = updater.import_parsed_dir(tmp_path, db_path=dbp, rkpp_db_path=rkpp_p)
    assert res["pets"] == 1 and res["skills"] == 1 and res["buffs"] == 1
    assert res["rkpp_entities"] >= 4
    assert res["proto_messages"] > 3000

    db = RocoDatabase(dbp)
    pet = db.get_pet(99002)
    assert pet is not None and pet.name == "星穹测试宠" and pet.skill_pool == (7999001,)
    sk = db.get_skill(7999001)
    assert sk is not None and sk.power == 110 and sk.element == "火" and sk.desc == "高威力测试技能"
    assert db.buff_mods(9900010) == {"phyAtkPercent": 20}

    # 验证 rkpp_data.sqlite 也同步写入
    conn = sqlite3.connect(str(rkpp_p))
    try:
        row = conn.execute("SELECT name, payload_msgpack FROM entity WHERE kind='skill' AND id=7999001").fetchone()
        assert row is not None and row[0] == "星穹烈焰"
        ps_row = conn.execute("SELECT payload_msgpack FROM entity WHERE kind='pet_skill' AND id=99002").fetchone()
        assert msgpack.unpackb(ps_row[0], raw=False)["level_skills"] == [7999001]
    finally:
        conn.close()


def test_db_summary_and_pvp_usage_table_dropped(tmp_path):
    dbp = _copy_db(tmp_path)
    s0 = updater.db_summary(dbp)
    assert s0["pets"] > 500 and s0["skills"] > 500 and s0["buffs"] > 500
    assert "pvp_usage" not in s0


def test_import_authority_dir(tmp_path):
    dbp = _copy_db(tmp_path)
    ad = tmp_path / "auth"
    ad.mkdir()
    (ad / "petbase.json").write_text(json.dumps({
        "99999": {
            "name": "测试新宠", "unit_type": [4], "max_energy": 10, "pet_feature": 0,
            "hp_max_race": 100, "phy_attack_race": 100, "spe_attack_race": 100,
            "phy_defence_race": 100, "spe_defence_race": 100, "speed_race": 100,
        }
    }, ensure_ascii=False), encoding="utf-8")
    r = updater.import_authority_dir(ad, dbp)
    assert r["pets"] == 1
    db = RocoDatabase(dbp)
    assert db.get_pet(99999).name == "测试新宠"


def test_one_click_update_pak_only(tmp_path, monkeypatch):
    dbp = _copy_db(tmp_path)
    rkpp_p = _copy_rkpp_db(tmp_path)
    parsed_dir = tmp_path / "parsed"
    bin_comp = parsed_dir / "NRC" / "Content" / "ScriptC" / "Data" / "Bin" / "BinDataCompressed"
    bin_comp.mkdir(parents=True)
    (bin_comp / "PETBASE_CONF.json").write_text(json.dumps({"RocoDataRows": {
        "99003": {
            "id": 99003, "name": "一键更新宠", "unit_type": [5], "max_energy": 10, "pet_feature": 0,
            "hp_max_race": 100, "phy_attack_race": 100, "spe_attack_race": 100,
            "phy_defence_race": 100, "spe_defence_race": 100, "speed_race": 100,
        }
    }}, ensure_ascii=False), encoding="utf-8")

    def fake_unpack(**kwargs):
        return {
            "paks_path": str(tmp_path / "Paks"),
            "out_dir": str(parsed_dir),
            "mounted_vfs": 3,
            "mounted_files": 1200,
            "exported": 50,
            "skipped": 0,
            "failed": 0,
        }

    monkeypatch.setattr(updater, "unpack_paks", fake_unpack)

    res = updater.one_click_update(
        paks_path=tmp_path / "Paks",
        db_path=dbp,
        rkpp_db_path=rkpp_p,
    )
    assert res["ok"] is True
    assert res["pak"]["pets"] == 1
    assert res["warnings"] == []
    db_chk = sqlite3.connect(str(dbp))
    try:
        names = {r[0] for r in db_chk.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        db_chk.close()
    assert "pvp_usage" not in names
    assert RocoDatabase(dbp).get_pet(99003).name == "一键更新宠"


def test_bundled_nrc_unpack_exe_ready():
    import subprocess
    exe = paths.unpacker_exe()
    assert exe.is_file(), f"缺少内置解包引擎: {exe}"
    proc = subprocess.run([str(exe), "--help"], capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0
    assert "--paks" in proc.stdout and "NRC/Content/ScriptC/Data/Bin/" in proc.stdout


def test_unpack_paks_aborts_on_unloaded_vfx(tmp_path, monkeypatch):
    paks_dir = tmp_path / "Paks"
    paks_dir.mkdir()
    (paks_dir / "a.pak").write_bytes(b"PAK")
    fake_exe = tmp_path / "NrcUnpack.exe"
    fake_exe.write_bytes(b"EXE")

    class _FakeProc:
        stdout = io.StringIO("MOUNTED 103 1000\nUNLOADED 43\nTOTAL 10 0\nDONE 10 0 0\n")

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(updater.subprocess, "Popen", lambda *a, **kw: _FakeProc())
    with pytest.raises(RuntimeError, match="43 个游戏 pak 包未能挂载"):
        updater.unpack_paks(paks_dir, out_dir=tmp_path / "out", unpacker_path=fake_exe)
