"""适配器测试：内置 capture/rkpp 独立导入、枚举网卡、转换事件且无外部路径依赖。"""
from pathlib import Path

from capture.rkpp_adapter import CaptureService, EventConverter, RKPP_DIR, ROOT


def test_rkpp_is_self_contained():
    assert RKPP_DIR.resolve().is_relative_to(ROOT.resolve())
    assert (RKPP_DIR / "rkpp_data.sqlite").exists()


def test_converter_enter_and_actions():
    c = EventConverter()
    c.convert("roster_init", {"creatures": [{"pet_id": 3006}]})
    evs = c.convert("battle_enter", {"detail": {"round": 1, "weather_id": 0, "wrappers": [
        {"pet_id": 3006, "name": "火神", "slot": 1, "battle_max_hp": 300, "current_hp": 300, "battle_stats": [300, 200, 100, 150, 120, 180],
         "dynamic_skills": [{"skill_id": 7040370}], "types": []},
        {"pet_id": 3037, "name": "岚鸟", "slot": 1, "battle_max_hp": 280, "current_hp": 280, "battle_stats": [], "dynamic_skills": []}]}})
    assert len(evs[0]["my"]) == 1 and len(evs[0]["enemy"]) == 1
    detail = {"packet_state": 1, "packet_phase": 1, "packet_index": 1, "entries": [
        {"type": 1, "kind": "skill_cast", "actor_side": 401, "skill_id": 7040370, "energy_after": 7},
        {"type": 4, "kind": "damage", "target_side": 1, "damage_target_side": 1, "damage": 88, "target_hp_after": 212, "skill_id": 7040370},
        {"type": 7, "kind": "defeat", "actor_side": 1}]}
    evs = c.convert("action_resolve", {"detail": detail})
    assert [e["kind"] for e in evs] == ["skill_cast", "damage", "defeat"]
    assert evs[0]["side"] == "enemy" and evs[1]["target_side"] == "my"
    assert c.convert("action_resolve", {"detail": detail}) == []


def test_schema_pvp_enter_and_perform():
    c = EventConverter()
    decoded_enter = {
        "round": 1, "weather_id": 0,
        "init_info": {
            "battler_uin": 10001,
            "player_team": [{
                "base": {"role_uin": 10001},
                "pets": [
                    {"battle_inside_pet_info": {"pet_id": 101, "pos": 1, "is_entered": True, "base_conf_id": 3006,
                                                "battle_attr": [0, 420, 285, 130, 196, 155, 273] + [0]*18 + [420],
                                                "skill_round_data": [{"skill_id": 7040370}]},
                     "battle_common_pet_info": {"level": 60, "energy": 10}},
                    {"battle_inside_pet_info": {"pet_id": 102, "pos": 0, "base_conf_id": 3066,
                                                "battle_attr": [0, 380, 230, 220, 210, 150, 273] + [0]*18 + [380]},
                     "battle_common_pet_info": {"level": 60, "energy": 10}},
                ],
            }],
            "enemy_team": [{
                "base": {"role_uin": 20002},
                "pets": [
                    {"battle_inside_pet_info": {"pet_id": 201, "pos": 1, "is_entered": True, "base_conf_id": 3037,
                                                "battle_attr": [0, 374, 0, 0, 0, 0, 0] + [0]*18 + [374]},
                     "battle_common_pet_info": {"level": 60, "energy": 10}},
                    {"battle_inside_pet_info": {"pet_id": 202, "pos": 0, "base_conf_id": 3437,
                                                "battle_attr": [0, 450, 0, 0, 0, 0, 0] + [0]*18 + [450]},
                     "battle_common_pet_info": {"level": 60, "energy": 10}},
                ],
            }],
        },
    }
    evs = c.convert("battle_enter", {}, decoded=decoded_enter, opcode=0x1316)
    assert len(evs) == 1 and len(evs[0]["my"]) == 2 and len(evs[0]["enemy"]) == 2
    assert evs[0]["my"][0]["pet_id"] == 3006 and evs[0]["enemy"][0]["pet_id"] == 3037
    assert c.unit_map[101] == ("my", 0) and c.unit_map[202] == ("enemy", 1)

    decoded_perf = {
        "perform_cmd": {
            "round": 1, "seq_num": 5,
            "perform_info": [
                {"type": {"value": 1}, "group_id": 1, "exec_index": 1,
                 "skill_cast": {"caster_id": 201, "skill_id": 7040370},
                 "sync_data": {"pet_sync_info": [{"pet_id": 201, "energy_result": 8}]}},
                {"type": {"value": 4}, "group_id": 1, "exec_index": 2,
                 "damage_info": {"caster_id": 201, "target_id": 101, "source_id": 7040370},
                 "sync_data": {"pet_sync_info": [{"pet_id": 101, "damage_result": 120, "hp_result": 300}]}},
                {"type": {"value": 2}, "group_id": 1, "exec_index": 3,
                 "buff_change": {"target_id": 201, "buff_id": 20010010, "type": {"value": 1}}},
                {"type": {"value": 2}, "group_id": 1, "exec_index": 4,
                 "buff_change": {"target_id": 201, "buff_id": 20010010, "type": {"value": 3}}},
                {"type": {"value": 13}, "group_id": 2, "exec_index": 5,
                 "change_pet": {"rest_pet_id": 201, "battle_pet_id": 202}},
            ],
        }
    }
    evs2 = c.convert("pvp_perform", {}, decoded=decoded_perf, opcode=0x13FC)
    assert [e["kind"] for e in evs2] == ["skill_cast", "damage", "effect_apply", "effect_remove", "switch"]
    assert evs2[0]["side"] == "enemy" and evs2[0]["slot"] == 0
    assert evs2[1]["target_side"] == "my" and evs2[1]["damage"] == 120 and evs2[1]["hp_after"] == 300
    assert evs2[4] == {"kind": "switch", "side": "enemy", "slot": 1, "rest_slot": 0}
    # 同一包从虚拟网卡+物理网卡重复到达时应被去重
    assert c.convert("pvp_perform", {}, decoded=decoded_perf, opcode=0x13FC) == []


def test_pvp_unseen_enemy_switch_and_supply_and_dedupe():
    from core.battle_tracker import BattleTracker
    from core.database import RocoDatabase

    db = RocoDatabase()
    tr = BattleTracker(db)
    c = EventConverter()

    # 进场只发了对手第 1 只精灵（真实 PVP 隐藏后排机制）
    enter = {
        "round": 1, "data_seq_num": 1,
        "init_info": {
            "battle_id": 8888, "battler_uin": 10001,
            "player_team": [{"base": {"role_uin": 10001}, "pets": [
                {"battle_inside_pet_info": {"pet_id": 101, "pos": 1, "is_entered": True, "base_conf_id": 3006,
                                            "battle_attr": [0, 420, 285, 130, 196, 155, 273] + [0]*18 + [420]},
                 "battle_common_pet_info": {"level": 60, "energy": 10}},
            ]}],
            "enemy_team": [{"base": {"role_uin": 20002}, "pets": [
                {"battle_inside_pet_info": {"pet_id": 401, "pos": 1, "is_entered": True, "base_conf_id": 3037,
                                            "battle_attr": [0, 374, 0, 0, 0, 0, 0] + [0]*18 + [374]},
                 "battle_common_pet_info": {"level": 60, "energy": 10}},
            ]}],
        },
    }
    evs1 = c.convert("battle_enter", {}, decoded=enter, opcode=0x1316)
    assert len(evs1) == 1
    for e in evs1:
        tr.on_event(e)
    # 双网卡重复 0x1316 应被忽略
    assert c.convert("battle_enter", {}, decoded=enter, opcode=0x1316) == []

    # 对手主动换上未出现过的第 2 只精灵 (BPT_CHANGE_PET = 13)
    sw = {
        "perform_cmd": {
            "round": 2, "seq_num": 9,
            "perform_info": [{
                "type": {"value": 13}, "group_id": 1, "exec_index": 1,
                "change_pet": {
                    "player_id": 20002, "rest_pet_id": 401, "battle_pet_id": 402,
                    "battle_pet_info": {
                        "battle_inside_pet_info": {"pet_id": 402, "pos": 1, "is_entered": True, "base_conf_id": 3437,
                                                   "is_player_enemy": True,
                                                   "battle_attr": [0, 450, 0, 0, 0, 0, 0] + [0]*18 + [450]},
                        "battle_common_pet_info": {"level": 60, "energy": 10},
                    },
                },
            }],
        }
    }
    evs2 = c.convert("action_resolve", {"detail": {"entries": [{"type": 1}]}}, decoded=sw, opcode=0x1324)
    assert len(evs2) == 1 and evs2[0]["kind"] == "pet_state" and evs2[0]["slot"] == 1
    for e in evs2:
        tr.on_event(e)
    assert len(tr.team["enemy"]) == 2
    assert tr.team["enemy"][0].name == "岚鸟"
    assert tr.active_pet("enemy").name == "燃薪虫"
    # 重复包即使带 legacy entries 也绝不穿透重放
    assert c.convert("action_resolve", {"detail": {"entries": [{"type": 1, "kind": "skill_cast", "actor_side": 401, "skill_id": 7040370}]}}, decoded=sw, opcode=0x1324) == []

    # 对手倒下后补宠上场第 3 只 (BPT_SUPPLY_PET = 37)
    sup = {
        "perform_cmd": {
            "round": 3, "seq_num": 12,
            "perform_info": [{
                "type": {"value": 37}, "group_id": 1, "exec_index": 1,
                "supply_pet": {
                    "player_id": 20002,
                    "pet_infos": [{
                        "pet_id": 403, "pet_pos": 1,
                        "pet_info": {
                            "battle_inside_pet_info": {"pet_id": 403, "pos": 1, "is_entered": True, "base_conf_id": 3332,
                                                       "is_player_enemy": True,
                                                       "battle_attr": [0, 410, 0, 0, 0, 0, 0] + [0]*18 + [410]},
                            "battle_common_pet_info": {"level": 60, "energy": 10},
                        },
                    }],
                },
            }],
        }
    }
    evs3 = c.convert("action_resolve", {}, decoded=sup, opcode=0x1324)
    for e in evs3:
        tr.on_event(e)
    assert len(tr.team["enemy"]) == 3
    assert tr.active_pet("enemy").name == "千棘盔"


def test_protocol_change_pet_cleans_temp_keeps_freeze_and_tracks_bgs_area():
    from core.battle_tracker import BattleTracker
    from core.database import RocoDatabase

    db = RocoDatabase()
    tr = BattleTracker(db)
    c = EventConverter()
    enter = {
        "round": 1,
        "init_info": {
            "battler_uin": 10001,
            "player_team": [{
                "base": {"role_uin": 10001},
                "pets": [
                    {"battle_inside_pet_info": {
                        "pet_id": 101, "pos": 1, "is_entered": True, "base_conf_id": 3006,
                        "battle_attr": [0, 420, 285, 130, 196, 155, 273] + [0]*18 + [420],
                        "buffs": [
                            {"buff_id": 20010010, "stack": 1},  # temp
                            {"buff_id": 20580010, "stack": 1},  # 冻结 persist
                            {"buff_id": 20230020, "stack": 1, "group_sign": [26]},  # area
                        ],
                    }, "battle_common_pet_info": {"level": 60, "energy": 10}},
                    {"battle_inside_pet_info": {
                        "pet_id": 102, "pos": 0, "is_entered": False, "base_conf_id": 3037,
                        "battle_attr": [0, 380, 230, 220, 210, 150, 273] + [0]*18 + [380],
                    }, "battle_common_pet_info": {"level": 60, "energy": 10}},
                ],
            }],
            "enemy_team": [{
                "base": {"role_uin": 20002},
                "pets": [{
                    "battle_inside_pet_info": {"pet_id": 401, "pos": 1, "is_entered": True, "base_conf_id": 3037,
                                               "is_player_enemy": True, "battle_attr": [0, 400] + [0]*24},
                    "battle_common_pet_info": {"level": 60, "energy": 10},
                }],
            }],
        },
    }
    for e in c.convert("battle_enter", {}, decoded=enter, opcode=0x1316):
        tr.on_event(e)
    assert set(tr.team["my"][0].buffs.keys()) == {20010010, 20580010, 20230020}

    # 轻量换宠包（不带 battle_pet_info）
    sw_pkt = {
        "perform_cmd": {
            "round": 2, "seq_num": 5,
            "perform_info": [{
                "type": {"value": 13}, "group_id": 1, "exec_index": 1,
                "change_pet": {"player_id": 10001, "rest_pet_id": 101, "battle_pet_id": 102},
            }],
        }
    }
    for e in c.convert("action_resolve", {}, decoded=sw_pkt, opcode=0x1324):
        tr.on_event(e)
    assert tr.active["my"] == 1
    assert tr.team["my"][0].buffs == {20580010: 1}
    assert tr.team["my"][1].buffs == {20230020: 1}


def test_audit_all_10_protocol_categories():
    from core.battle_tracker import BattleTracker
    from core.database import RocoDatabase

    db = RocoDatabase()
    tr = BattleTracker(db)
    c = EventConverter()

    # 进场：敌方带 extra_sdt（额外水系=5），天气=3（小雨）
    enter = {
        "round": 1, "weather_id": 3,
        "init_info": {
            "battler_uin": 10001,
            "player_team": [{
                "base": {"role_uin": 10001},
                "pets": [{
                    "battle_inside_pet_info": {
                        "pet_id": 101, "pos": 1, "is_entered": True, "base_conf_id": 3006,
                        "battle_attr": [0, 420, 285, 130, 196, 155, 273] + [0]*18 + [420],
                        "skill_round_data": [{"skill_id": 7040370}, {"skill_id": 7020780}],
                    }, "battle_common_pet_info": {"level": 60, "energy": 10},
                }],
            }],
            "enemy_team": [{
                "base": {"role_uin": 20002},
                "pets": [{
                    "battle_inside_pet_info": {
                        "pet_id": 401, "pos": 1, "is_entered": True, "base_conf_id": 3037,
                        "is_player_enemy": True,
                        "extra_sdt": [{"result": 5}],  # 额外水系
                        "battle_attr": [0, 380] + [0]*23 + [380],
                    }, "battle_common_pet_info": {"level": 60, "energy": 10},
                }],
            }],
        },
    }
    for e in c.convert("battle_enter", {}, decoded=enter, opcode=0x1316):
        tr.on_event(e)

    # #7 天气中文名 & #10 extra_sdt 动态附加属性
    snap0 = tr.snapshot()
    assert snap0["weather"] == "小雨"
    assert "水" in snap0["enemy"]["types"]

    # #2 被动(type=2)/反击(type=3)/被打断(is_interupt=True)技能不污染对手 4 技能槽与 casts
    en_def_before = list(tr.team["enemy"][0].ranges["physicalDefense"])
    perf1 = {
        "perform_cmd": {
            "round": 1, "seq_num": 1,
            "perform_info": [
                {"type": {"value": 1}, "group_id": 1, "exec_index": 1,
                 "skill_cast": {"caster_id": 401, "skill_id": 7040370, "type": {"value": 2}}},
                {"type": {"value": 1}, "group_id": 1, "exec_index": 2,
                 "skill_cast": {"caster_id": 401, "skill_id": 7020780, "type": {"value": 1}, "is_interupt": True}},
                # #1 暴击伤害 + 护盾：绝不应错误收窄敌方物防，同时应更新护盾值
                {"type": {"value": 4}, "group_id": 2, "exec_index": 3,
                 "damage_info": {"caster_id": 101, "target_id": 401, "source_id": 7040370,
                                 "is_critical": True, "has_shield": True},
                 "sync_data": {"pet_sync_info": [{"pet_id": 401, "damage_result": 180, "hp_result": 300, "shield_result": 60}]}},
                # #5 连击技能：暴露敌方技能但不重复塞 casts
                {"type": {"value": 30}, "group_id": 3, "exec_index": 4,
                 "combo_skill_cast": {"caster_id": 401, "skill_id": 7040370, "type": {"value": 1}, "combo_index": 1, "combo_count": 2},
                 "sync_data": {"pet_sync_info": [{"pet_id": 401, "energy_result": 7}]}},
                # #3 吹飞 (dead_type=3) 不应标为阵亡
                {"type": {"value": 7}, "group_id": 4, "exec_index": 5,
                 "dead_info": {"target_id": 401, "dead_type": {"value": 3}}},
                # #7 天气变为暴雨(4)，第2回合到期
                {"type": {"value": 22}, "group_id": 5, "exec_index": 6,
                 "weather_change": {"weather_id": 4, "weather_expire_round": 2}},
                # #8 技能槽位交换（我方 1/2 号位互换）
                {"type": {"value": 38}, "group_id": 6, "exec_index": 7,
                 "skill_pos_change": {"pet_id": 101, "skill_pos_infos": [{"skill_id": 7020780, "old_pos": 2, "new_pos": 1}]}},
            ],
        }
    }
    for e in c.convert("pvp_perform", {}, decoded=perf1, opcode=0x13FC):
        tr.on_event(e)

    assert tr.team["enemy"][0].ranges["physicalDefense"] == en_def_before  # 暴击/护盾不误收窄
    assert tr.team["enemy"][0].shield == 60  # #6 护盾已同步
    assert tr.team["enemy"][0].alive is True  # #3 吹飞未误判阵亡
    assert tr.team["enemy"][0].skills == [7040370]  # 仅连击主动招暴露，被动与被打断未混入
    assert tr.team["enemy"][0].energy == 7
    assert tr.weather == "暴雨"
    assert tr.team["my"][0].skills[:2] == [7020780, 7040370]  # #8 槽位互换生效

    # #4 正常击倒后复活 (BPT_REVIVE=8) + 局内进化 (BPT_PET_EVOLUTION=20)
    perf2 = {
        "perform_cmd": {
            "round": 2, "seq_num": 2,
            "perform_info": [
                {"type": {"value": 7}, "group_id": 1, "exec_index": 1,
                 "dead_info": {"target_id": 401, "dead_type": {"value": 0}}},
                {"type": {"value": 8}, "group_id": 2, "exec_index": 2,
                 "revive_info": {"uin": 20002, "pet": {
                     "battle_inside_pet_info": {"pet_id": 401, "base_conf_id": 3037, "is_player_enemy": True,
                                                "battle_attr": [0, 380] + [0]*23 + [190]},
                     "battle_common_pet_info": {"level": 60, "energy": 5},
                 }}},
                {"type": {"value": 20}, "group_id": 3, "exec_index": 3,
                 "pet_evolution": {"pet_id": 401, "pet_info": {
                     "battle_inside_pet_info": {"pet_id": 401, "base_conf_id": 3006, "is_player_enemy": True,
                                                "battle_attr": [0, 420] + [0]*23 + [250]},
                     "battle_common_pet_info": {"level": 60, "energy": 6},
                 }}},
            ],
        }
    }
    for e in c.convert("pvp_perform", {}, decoded=perf2, opcode=0x13FC):
        tr.on_event(e)
    assert len(tr.team["enemy"]) == 1  # 原地进化，不新增假槽位
    assert tr.team["enemy"][0].alive is True and tr.team["enemy"][0].cur_hp == 250
    assert tr.team["enemy"][0].pet_id == 3006 and tr.team["enemy"][0].name == "火神"

    # 回合推进到第3回合：天气到期自动清除
    tr.on_event({"kind": "round_start", "round": 3})
    assert tr.weather == ""

    # #9 0x132D 强制结束通知
    for e in c.convert("unknown", {}, decoded={"reason": 1}, opcode=0x132D):
        tr.on_event(e)
    assert tr.finished is True and "强制结束" in tr.phase


def test_new_pvp_protocol_fields_temp_level_max_energy_actual_cost_and_clone():
    from core.battle_tracker import BattleTracker
    from core.database import RocoDatabase

    db = RocoDatabase()
    tr = BattleTracker(db)
    c = EventConverter()
    c.my_uin = 10001

    # 进场携带 temp_level=99、max_energy=15 以及 CLONE(2) 替代 ORIGIN(1) 的 skill_round_data
    enter = {
        "round": 1, "weather_id": 15,
        "init_info": {
            "battle_id": 99001, "battler_uin": 10001,
            "player_team": [
                {"base": {"role_uin": 10001}, "pets": [
                    {"battle_inside_pet_info": {
                        "pet_id": 201, "base_conf_id": 3006, "pos": 1, "is_entered": True,
                        "temp_level": 99, "max_energy": 15,
                        "battle_attr": [0, 520, 310, 200, 210, 190, 250] + [0]*18 + [520],
                        "skill_round_data": [
                            {"skill_id": 7040370, "pos": 1, "skill_change_status": {"value": 1}},
                            {"skill_id": 7040390, "pos": 1, "change_src_skill": 7040370, "skill_change_status": {"value": 2}},
                            {"skill_id": 7020780, "pos": 2, "skill_change_status": {"value": 0}},
                        ],
                    }, "battle_common_pet_info": {"level": 60, "energy": 12}},
                ]},
            ],
            "enemy_team": [
                {"base": {"role_uin": 20002}, "pets": [
                    {"battle_inside_pet_info": {
                        "pet_id": 401, "base_conf_id": 3168, "pos": 1, "is_entered": True,
                        "is_player_enemy": True, "temp_level": 65,
                        "battle_attr": [0, 460] + [0]*23 + [460],
                    }, "battle_common_pet_info": {"level": 60, "energy": 10}},
                ]},
            ],
        },
    }
    for e in c.convert("battle_enter", {}, decoded=enter, opcode=0x1335):
        tr.on_event(e)
    assert tr.weather == "永夜"
    assert tr.team["my"][0].level == 99 and tr.team["my"][0].base_level == 60
    assert tr.team["my"][0].max_energy == 15
    assert tr.team["my"][0].skills == [7040390, 7020780]  # ORIGIN(1) 已被 CLONE(2) 替代，不重复占位
    assert tr.team["enemy"][0].level == 65

    # perform 中通过 pet_sync_info 同步 temp_level=70 / max_energy=20，并通过 actual_cost_energy 扣减能量
    perf = {
        "perform_cmd": {
            "round": 1, "seq_num": 1,
            "perform_info": [
                {"type": {"value": 1}, "group_id": 1, "exec_index": 1,
                 "skill_cast": {"caster_id": 201, "skill_id": 7040390, "type": {"value": 1}, "actual_cost_energy": 4},
                 "sync_data": {"pet_sync_info": [
                     {"pet_id": 401, "temp_level": 70, "max_energy": 20},
                 ]}},
            ],
        }
    }
    for e in c.convert("pvp_perform", {}, decoded=perf, opcode=0x13FC):
        tr.on_event(e)
    assert tr.team["my"][0].energy == 8  # 12 - actual_cost_energy(4)
    assert tr.team["enemy"][0].level == 70 and tr.team["enemy"][0].max_energy == 20

    # BattleSkillCast.is_disable=True 不应计入对手已暴露技能槽或 casts
    perf_dis = {
        "perform_cmd": {
            "round": 2, "seq_num": 1,
            "perform_info": [
                {"type": {"value": 1}, "group_id": 2, "exec_index": 1,
                 "skill_cast": {"caster_id": 401, "skill_id": 7040370, "type": {"value": 1}, "is_disable": True}},
            ],
        }
    }
    for e in c.convert("pvp_perform", {}, decoded=perf_dis, opcode=0x13FC):
        tr.on_event(e)
    assert tr.team["enemy"][0].skills == []


def test_wish_skill_extra_slot_protection_and_dimo_slot1_replace():
    """额外愿力冲击不占用常规 4 槽；觉醒迪莫特性将 1 号位替换为愿力冲击时正常原地替换。"""
    from core.battle_tracker import BattleTracker
    from core.database import RocoDatabase

    db = RocoDatabase()
    tr = BattleTracker(db)
    c = EventConverter()
    c.my_uin = 10001

    # 进场：skill_round_data 中混入 sp_energy_skill=1 与 pos=5 的额外愿力冲击，应被过滤，保留原 4 招
    enter = {
        "round": 1,
        "init_info": {
            "battle_id": 99002, "battler_uin": 10001,
            "player_team": [
                {"base": {"role_uin": 10001}, "pets": [
                    {"battle_inside_pet_info": {
                        "pet_id": 201, "base_conf_id": 5025, "pos": 1, "is_entered": True,
                        "battle_attr": [0, 360, 200, 280, 200, 210, 260] + [0] * 18 + [360],
                        "skill_round_data": [
                            {"skill_id": 7700005, "pos": 0, "sp_energy_skill": 1},
                            {"skill_id": 7060170, "pos": 1},
                            {"skill_id": 7060240, "pos": 2},
                            {"skill_id": 7060250, "pos": 3},
                            {"skill_id": 7060260, "pos": 4},
                            {"skill_id": 7700001, "pos": 5},
                        ],
                    }, "battle_common_pet_info": {"level": 60, "energy": 10}},
                ]},
            ],
            "enemy_team": [
                {"base": {"role_uin": 20002}, "pets": [
                    {"battle_inside_pet_info": {
                        "pet_id": 401, "base_conf_id": 3006, "pos": 1, "is_entered": True,
                        "is_player_enemy": True,
                        "battle_attr": [0, 360] + [0] * 23 + [360],
                    }, "battle_common_pet_info": {"level": 60, "energy": 10}},
                ]},
            ],
        },
    }
    for e in c.convert("battle_enter", {}, decoded=enter, opcode=0x1316):
        tr.on_event(e)
    assert tr.team["my"][0].skills == [7060170, 7060240, 7060250, 7060260]

    # 额外愿力槽通过 skill_change_sync_info 同步（sp_energy_skill=1 或 pos=0 / pos=5）：绝不覆盖 1 号位
    perf_extra = {
        "perform_cmd": {
            "round": 1, "seq_num": 1,
            "perform_info": [
                {"type": {"value": 19}, "group_id": 1, "exec_index": 1,
                 "sync_data": {"skill_change_sync_info": [
                     {"pet_id": 201, "skill_data": {"skill_id": 7700005, "pos": 0, "sp_energy_skill": 1}},
                     {"pet_id": 201, "skill_data": {"skill_id": 7700005, "pos": 0}},
                     {"pet_id": 201, "skill_data": {"skill_id": 7700005, "pos": 5}},
                 ]}},
            ],
        }
    }
    for e in c.convert("pvp_perform", {}, decoded=perf_extra, opcode=0x13FC):
        tr.on_event(e)
    assert tr.team["my"][0].skills == [7060170, 7060240, 7060250, 7060260]

    # 觉醒迪莫特性触发：将 1 号位 (pos=1, original_skill_id=7060170) 替换为光系愿力冲击 (7700005)
    perf_dimo = {
        "perform_cmd": {
            "round": 2, "seq_num": 2,
            "perform_info": [
                {"type": {"value": 19}, "group_id": 2, "exec_index": 1,
                 "sync_data": {"skill_change_sync_info": [
                     {"pet_id": 201, "skill_data": {"skill_id": 7700005, "original_skill_id": 7060170, "pos": 1, "sp_energy_skill": 0}},
                 ]}},
            ],
        }
    }
    for e in c.convert("pvp_perform", {}, decoded=perf_dimo, opcode=0x13FC):
        tr.on_event(e)
    assert tr.team["my"][0].skills == [7700005, 7060240, 7060250, 7060260]


def test_pvp_enemy_switch_and_supply_with_low_unit_ids_never_hijacks_my_side():
    """复现实测问题：PvP 中敌方未暴露后排 unit_id 落在 1..99 时，换宠/补宠必须更新上方敌方，绝不能覆盖下方我方。"""
    from core.battle_tracker import BattleTracker
    from core.database import RocoDatabase

    db = RocoDatabase()
    tr = BattleTracker(db)
    c = EventConverter()
    c.my_uin = 10001

    # 场景 1：我方 unit_id=1..2，敌方首发 unit_id=7，敌方隐藏 2/3 号宠 unit_id=8, 9（均在 1..99！）
    enter = {
        "round": 1,
        "init_info": {
            "battle_id": 99100, "battler_uin": 10001,
            "player_team": [
                {"base": {"role_uin": 10001}, "pets": [
                    {"battle_inside_pet_info": {
                        "pet_id": 1, "base_conf_id": 3006, "pos": 1, "is_entered": True, "owner_uin": 10001,
                        "battle_attr": [0, 350, 260, 220, 200, 190, 240] + [0] * 18 + [350],
                        "skill_round_data": [{"skill_id": 7040370, "pos": 1}],
                    }, "battle_common_pet_info": {"level": 60, "energy": 10}},
                    {"battle_inside_pet_info": {
                        "pet_id": 2, "base_conf_id": 3004, "pos": 0, "is_entered": False, "owner_uin": 10001,
                        "battle_attr": [0, 340, 210, 250, 200, 210, 250] + [0] * 18 + [340],
                        "skill_round_data": [{"skill_id": 7060170, "pos": 1}],
                    }, "battle_common_pet_info": {"level": 60, "energy": 10}},
                ]},
            ],
            "enemy_team": [
                {"base": {"role_uin": 20002}, "pets": [
                    {"battle_inside_pet_info": {
                        "pet_id": 7, "base_conf_id": 3037, "pos": 1, "is_entered": True,
                        "is_player_enemy": True, "owner_uin": 20002,
                        "battle_attr": [0, 320] + [0] * 23 + [320],
                    }, "battle_common_pet_info": {"level": 60, "energy": 10}},
                ]},
            ],
        },
    }
    for e in c.convert("battle_enter", {}, decoded=enter, opcode=0x1316):
        tr.on_event(e)
    assert tr.active_pet("my").pet_id == 3006
    assert tr.active_pet("enemy").pet_id == 3037

    # 敌方换宠：unit_id=8 (燃薪虫 3437) 换下 unit_id=7（即使不带 owner_uin，也应由 rest_pet_id / player_id / is_player_enemy 归属敌方）
    perf_sw = {
        "perform_cmd": {
            "round": 1, "seq_num": 1,
            "perform_info": [
                {"type": {"value": 13}, "group_id": 1, "exec_index": 1,
                 "change_pet": {
                     "player_id": 20002, "rest_pet_id": 7, "battle_pet_id": 8,
                     "battle_pet_info": {
                         "battle_inside_pet_info": {
                             "pet_id": 8, "base_conf_id": 3437, "pos": 1, "is_entered": True,
                             "is_player_enemy": True,
                             "battle_attr": [0, 360] + [0] * 23 + [360],
                         },
                         "battle_common_pet_info": {"level": 60, "energy": 10},
                     },
                 }},
            ],
        }
    }
    for e in c.convert("pvp_perform", {}, decoded=perf_sw, opcode=0x13FC):
        tr.on_event(e)
    assert tr.active_pet("enemy").pet_id == 3437
    assert tr.active_pet("my").pet_id == 3006
    assert len(tr.team["my"]) == 2 and len(tr.team["enemy"]) == 2

    # 敌方阵亡后补宠：unit_id=9 (岚鸟以外新宠 3011) 且 sync_data.pet_info 带回已休整的 7 号宠 (is_entered=True, pos=0)
    perf_sup = {
        "perform_cmd": {
            "round": 2, "seq_num": 2,
            "perform_info": [
                {"type": {"value": 37}, "group_id": 2, "exec_index": 1,
                 "supply_pet": {
                     "player_id": 20002,
                     "pet_infos": [{
                         "pet_id": 9,
                         "pet_info": {
                             "battle_inside_pet_info": {
                                 "pet_id": 9, "base_conf_id": 3011, "pos": 1, "is_entered": True,
                                 "battle_attr": [0, 310] + [0] * 23 + [310],
                             },
                             "battle_common_pet_info": {"level": 60, "energy": 10},
                         },
                     }],
                 },
                 "sync_data": {"pet_info": [
                     {"battle_inside_pet_info": {
                         "pet_id": 7, "base_conf_id": 3037, "pos": 0, "is_entered": True,
                         "battle_attr": [0, 320] + [0] * 23 + [200],
                     }, "battle_common_pet_info": {"level": 60, "energy": 8}},
                 ]}},
            ],
        }
    }
    for e in c.convert("pvp_perform", {}, decoded=perf_sup, opcode=0x13FC):
        tr.on_event(e)
    assert tr.active_pet("enemy").pet_id == 3011  # 休整的 7 号宠 pos=0 不得把前台抢回
    assert tr.active_pet("my").pet_id == 3006
    assert len(tr.team["my"]) == 2 and len(tr.team["enemy"]) == 3

    # 场景 2：B 侧开局且未抓到登录包/无 battler_uin（player_team 是对手 unit_id=1，enemy_team 是我方 unit_id=401 带完整六维）
    c2 = EventConverter()
    tr2 = BattleTracker(db)
    enter_b = {
        "round": 1,
        "init_info": {
            "battle_id": 99101,
            "player_team": [
                {"base": {"role_uin": 20002}, "pets": [
                    {"battle_inside_pet_info": {
                        "pet_id": 1, "base_conf_id": 3037, "pos": 1, "is_entered": True,
                        "battle_attr": [0, 320] + [0] * 23 + [320],
                    }, "battle_common_pet_info": {"level": 60, "energy": 10}},
                ]},
            ],
            "enemy_team": [
                {"base": {"role_uin": 10001}, "pets": [
                    {"battle_inside_pet_info": {
                        "pet_id": 401, "base_conf_id": 3006, "pos": 1, "is_entered": True,
                        "battle_attr": [0, 350, 260, 220, 200, 190, 240] + [0] * 18 + [350],
                        "skill_round_data": [{"skill_id": 7040370, "pos": 1}],
                    }, "battle_common_pet_info": {"level": 60, "energy": 10}},
                ]},
            ],
        },
    }
    for e in c2.convert("battle_enter", {}, decoded=enter_b, opcode=0x1316):
        tr2.on_event(e)
    assert tr2.active_pet("my").pet_id == 3006
    assert tr2.active_pet("enemy").pet_id == 3037
    # 对手（在 player_team 侧）换上 unit_id=2，绝不能误归入我方
    perf_b = {
        "perform_cmd": {
            "round": 1, "seq_num": 1,
            "perform_info": [
                {"type": {"value": 13}, "group_id": 1, "exec_index": 1,
                 "change_pet": {
                     "player_id": 20002, "rest_pet_id": 1, "battle_pet_id": 2,
                     "battle_pet_info": {
                         "battle_inside_pet_info": {
                             "pet_id": 2, "base_conf_id": 3437, "pos": 1, "is_entered": True,
                             "battle_attr": [0, 360] + [0] * 23 + [360],
                         },
                         "battle_common_pet_info": {"level": 60, "energy": 10},
                     },
                 }},
            ],
        }
    }
    for e in c2.convert("pvp_perform", {}, decoded=perf_b, opcode=0x13FC):
        tr2.on_event(e)
    assert tr2.active_pet("enemy").pet_id == 3437
    assert tr2.active_pet("my").pet_id == 3006


def test_enemy_repeated_reentry_reuses_same_slot_and_preserves_state():
    """敌方同一只宠物反复切入场（即使 unit_id 变化/为 0/无 gid/异色 ID），必须复用原栏位且保留已暴露技能与持久 Buff。"""
    from core.battle_tracker import BattleTracker
    from core.database import RocoDatabase

    db = RocoDatabase()
    tr = BattleTracker(db)
    c = EventConverter()
    c.my_uin = 10001

    enter = {
        "round": 1,
        "init_info": {
            "battle_id": 99200, "battler_uin": 10001,
            "player_team": [
                {"base": {"role_uin": 10001}, "pets": [
                    {"battle_inside_pet_info": {
                        "pet_id": 1, "base_conf_id": 3006, "pos": 1, "is_entered": True, "owner_uin": 10001,
                        "battle_attr": [0, 350, 260, 220, 200, 190, 240] + [0] * 18 + [350],
                        "skill_round_data": [{"skill_id": 7040370, "pos": 1}],
                    }, "battle_common_pet_info": {"gid": 50001, "level": 60, "energy": 10}},
                ]},
            ],
            "enemy_team": [
                {"base": {"role_uin": 20002}, "pets": [
                    {"battle_inside_pet_info": {
                        "pet_id": 7, "base_conf_id": 3037, "pos": 1, "is_entered": True, "owner_uin": 20002,
                        "battle_attr": [0, 320] + [0] * 23 + [320],
                    }, "battle_common_pet_info": {"level": 60, "energy": 10}},
                ]},
            ],
        },
    }
    for e in c.convert("battle_enter", {}, decoded=enter, opcode=0x1316):
        tr.on_event(e)
    # 敌方 1 号宠 (3037 岚鸟) 暴露 1 招并挂上持久冻结
    tr.on_event({"kind": "skill_cast", "side": "enemy", "slot": 0, "skill_id": 7150110, "perform_type": 1})
    tr.on_event({"kind": "effect_apply", "side": "enemy", "slot": 0, "effect_id": 20580010, "stack": 2})

    # 切上 2 号宠 (3437 燃薪虫, unit_id=8)
    for e in c.convert("pvp_perform", {}, decoded={
        "perform_cmd": {"round": 1, "seq_num": 1, "perform_info": [
            {"type": {"value": 13}, "group_id": 1, "exec_index": 1,
             "change_pet": {
                 "player_id": 20002, "rest_pet_id": 7, "battle_pet_id": 8,
                 "battle_pet_info": {
                     "battle_inside_pet_info": {
                         "pet_id": 8, "base_conf_id": 3437, "pos": 1, "is_entered": True,
                         "battle_attr": [0, 360] + [0] * 23 + [360],
                     },
                     "battle_common_pet_info": {"gid": 90002, "level": 60, "energy": 10},
                 },
             }},
        ]}
    }, opcode=0x13FC):
        tr.on_event(e)
    assert len(tr.team["enemy"]) == 2 and tr.active_pet("enemy").pet_id == 3437

    # 反复切回 1 号宠 (3037)：故意给全新的 unit_id=17 且不带 gid（甚至异色 900003037），应复用 slot 0！
    for e in c.convert("pvp_perform", {}, decoded={
        "perform_cmd": {"round": 2, "seq_num": 2, "perform_info": [
            {"type": {"value": 13}, "group_id": 2, "exec_index": 1,
             "change_pet": {
                 "player_id": 20002, "rest_pet_id": 8, "battle_pet_id": 17,
                 "battle_pet_info": {
                     "battle_inside_pet_info": {
                         "pet_id": 17, "base_conf_id": 900003037, "pos": 1, "is_entered": True,
                         "battle_attr": [0, 320] + [0] * 23 + [280],
                     },
                     "battle_common_pet_info": {"level": 60, "energy": 9},
                 },
             }},
        ]}
    }, opcode=0x13FC):
        tr.on_event(e)
    assert len(tr.team["enemy"]) == 2
    assert tr.active["enemy"] == 0 and tr.active_pet("enemy").skills == [7150110]

    # 再切回 2 号宠 (3437)：给全新 unit_id=18 但同 gid=90002，以及 unit_id=0 同步包，均应复用 slot 1！
    for e in c.convert("pvp_perform", {}, decoded={
        "perform_cmd": {"round": 3, "seq_num": 3, "perform_info": [
            {"type": {"value": 13}, "group_id": 3, "exec_index": 1,
             "change_pet": {
                 "player_id": 20002, "rest_pet_id": 17, "battle_pet_id": 18,
                 "battle_pet_info": {
                     "battle_inside_pet_info": {
                         "pet_id": 0, "base_conf_id": 3437, "pos": 1, "is_entered": True,
                         "battle_attr": [0, 360] + [0] * 23 + [310],
                     },
                     "battle_common_pet_info": {"gid": 90002, "level": 60, "energy": 10},
                 },
             }},
        ]}
    }, opcode=0x13FC):
        tr.on_event(e)
    assert len(tr.team["enemy"]) == 2
    assert tr.active["enemy"] == 1 and tr.active_pet("enemy").cur_hp == 310

    # 其余 4 只不同敌宠依次上场，最终敌方恰好占满 6 个不重复栏位
    for seq, (uid, pid) in enumerate([(19, 3011), (20, 3004), (21, 3063), (22, 3107)], start=4):
        for e in c.convert("pvp_perform", {}, decoded={
            "perform_cmd": {"round": seq, "seq_num": seq, "perform_info": [
                {"type": {"value": 13}, "group_id": seq, "exec_index": 1,
                 "change_pet": {
                     "player_id": 20002, "rest_pet_id": 18, "battle_pet_id": uid,
                     "battle_pet_info": {
                         "battle_inside_pet_info": {
                             "pet_id": uid, "base_conf_id": pid, "pos": 1, "is_entered": True,
                             "battle_attr": [0, 330] + [0] * 23 + [330],
                         },
                         "battle_common_pet_info": {"level": 60, "energy": 10},
                     },
                 }},
            ]}
        }, opcode=0x13FC):
            tr.on_event(e)
    assert len(tr.team["enemy"]) == 6
    assert [p.pet_id for p in tr.team["enemy"]] == [3037, 3437, 3011, 3004, 3063, 3107]


def test_rkpp_import_and_ifaces():
    svc = CaptureService(lambda e: None)
    ifaces = svc.list_interfaces()
    assert isinstance(ifaces, list)
    log = ROOT / "logs" / "capture.log"
    assert not log.exists() or log.stat().st_size < 2 * 1024 * 1024
