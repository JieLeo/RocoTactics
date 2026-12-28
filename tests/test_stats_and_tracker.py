"""六维公式与单局战斗状态机自包含单元测试。"""
from capture.demo_replay import DemoBattle
from core import damage as dmg
from core import stats as st
from core.battle_tracker import BattleTracker
from core.constants import nature_multiplier
from core.database import RocoDatabase

db = RocoDatabase()

GOLDEN_STATS = [
    (("hp", 120, 60, 1.0), 425),
    (("hp", 120, 60, 1.2), 490),
    (("hp", 120, 0, 0.9), 347),
    (("hp", 65, 60, 1.0), 332),
    (("hp", 90, 30, 1.2), 399),
    (("speed", 130, 60, 1.2), 273),
    (("speed", 130, 60, 1.0), 236),
    (("speed", 130, 0, 0.9), 188),
    (("physicalAttack", 139, 60, 1.2), 285),
    (("physicalDefense", 94, 0, 1.0), 163),
    (("magicalDefense", 72, 6, 0.9), 134),
]


def test_stats_golden_values():
    for args, expected in GOLDEN_STATS:
        assert st.calc_stat(*args) == expected, args


def test_known_panel():
    s = st.calc_stats(db.find_pet("迪莫").race)
    assert s["hp"] > 0 and s["speed"] > 0
    assert st.hp_nature_hint(120, st.calc_stat("hp", 120, 60, 1.2)) == "生命+"
    assert st.hp_nature_hint(120, st.calc_stat("hp", 120, 0, 0.9)) == "生命-"


def test_damage_helpers():
    d = dmg.damage(300, 200, 80, 2, True)
    assert d["min"] > 0
    r = dmg.narrow_defense(d["min"], 300, 80, 2, True, None, 100, 400)
    assert r and r[0] <= 200 <= r[1]


def run_demo():
    demo = DemoBattle(db)
    tr = BattleTracker(db)
    snaps = []
    while demo.has_next():
        for ev in demo.next_step():
            tr.on_event(ev)
        snaps.append(tr.snapshot())
    return demo, tr, snaps


def test_demo_tracker_narrows_enemy_stats():
    demo, tr, snaps = run_demo()
    assert tr.finished
    en = tr.team["enemy"][0]
    true = demo.en[0]["stats"]
    for k, (lo, hi) in en.ranges.items():
        assert lo <= true[k] <= hi, (k, lo, hi, true[k])
    assert snaps[1]["enemy"]["skills"], "对手已暴露技能应被记录"
    assert snaps[1]["my_skills"] and snaps[1]["my_skills"][0].get("min") is not None
    assert snaps[1]["speed"]["verdict"] in ("我方先手", "敌方先手", "速度待定")


def test_manual_switch_and_reset():
    tr = BattleTracker(db)
    tr.set_pet("my", 0, db.find_pet("火神"))
    tr.set_pet("enemy", 0, db.find_pet("岚鸟"))
    snap = tr.snapshot()
    assert snap["my"]["name"] == "火神" and snap["enemy"]["name"] == "岚鸟"
    tr.reset()
    assert tr.snapshot()["my"] is None


def test_range_includes_minus_nature():
    tr = BattleTracker(db)
    pet = db.find_pet("岚鸟")
    tr.set_pet("enemy", 0, pet)
    for nat in ("brave", "timid", "bold", "adamant"):
        for k, (lo, hi) in tr.team["enemy"][0].ranges.items():
            v = st.calc_stat(k, pet.race[k], 60, nature_multiplier(nat, k))
            assert lo <= v <= hi, (nat, k, lo, v, hi)


def test_switch_buff_three_category_lifecycle():
    tr = BattleTracker(db)
    p0 = db.find_pet("火神")
    p1 = db.find_pet("岚鸟")
    tr.set_pet("my", 0, p0)
    tr.set_pet("my", 1, p1)
    tr.set_pet("enemy", 0, p1)
    tr.set_active("my", 0)

    # 1) 临时 Buff（物攻等级提升 20010010）
    tr.on_event({"kind": "effect_apply", "side": "my", "slot": 0, "effect_id": 20010010, "stack": 2})
    # 2) 随宠持久 Buff（冻结 20580010）
    tr.on_event({"kind": "effect_apply", "side": "my", "slot": 0, "effect_id": 20580010, "stack": 1})
    # 3) 场地印记（攻击印记 20230020，BGS_AREA=26）
    tr.on_event({"kind": "effect_apply", "side": "my", "slot": 0, "effect_id": 20230020, "stack": 1})
    # 4) 协议动态标记的未知场地印记
    tr.on_event({"kind": "effect_apply", "side": "my", "slot": 0, "effect_id": 99998888, "stack": 1, "is_area": True})

    # 切换到 1 号位（手动点后排或轻量 switch 包）
    tr.set_active("my", 1)
    old_buffs = tr.team["my"][0].buffs
    new_buffs = tr.team["my"][1].buffs
    assert 20010010 not in old_buffs, "临时 Buff 应随换宠清除"
    assert old_buffs.get(20580010) == 1, "冻结应保留在原精灵身上"
    assert 20230020 not in old_buffs and new_buffs.get(20230020) == 1, "场地印记应转移到新上场精灵"
    assert new_buffs.get(99998888) == 1, "协议动态 BGS_AREA 印记应转移到新上场精灵"

    # 切回 0 号位：冻结仍在，场地印记回迁，临时物攻提升不再残留
    tr.set_active("my", 0)
    back_buffs = tr.team["my"][0].buffs
    assert back_buffs.get(20580010) == 1
    assert back_buffs.get(20230020) == 1
    assert 20010010 not in back_buffs
    scopes = {b["id"]: b["scope"] for b in tr.snapshot()["my"]["buffs"]}
    assert scopes[20580010] == "persist"
    assert scopes[20230020] == "area"


def test_self_audit_buff_allowed_types_shuffle_and_missed_switch():
    tr = BattleTracker(db)
    p0 = db.find_pet("火神")
    p1 = db.find_pet("岚鸟")
    tr.set_pet("my", 0, p0)
    tr.set_pet("my", 1, p1)
    tr.set_pet("enemy", 0, p1)
    tr.set_active("my", 0)

    # 1) 拨浪鼓 (20230790): 仅毒系/萌系威力+10，火系技能不应触发
    tr.on_event({"kind": "effect_apply", "side": "my", "slot": 0, "effect_id": 20230790, "stack": 1})
    assert tr._buff_pct(tr.team["my"][0], "flatPowerBonus", move_element="火") == 0.0
    assert tr._buff_pct(tr.team["my"][0], "flatPowerBonus", move_element="毒") == 10.0
    assert tr._buff_pct(tr.team["my"][0], "flatPowerBonus", move_element="萌") == 10.0

    # 2) 多技能批量洗牌重排（SHUFFLE_POS）
    tr.team["my"][0].skills = [101, 102, 103, 104]
    tr.on_event({
        "kind": "skill_pos_change", "side": "my", "slot": 0,
        "moves": [
            {"skill_id": 101, "old_pos": 1, "new_pos": 3},
            {"skill_id": 102, "old_pos": 2, "new_pos": 1},
            {"skill_id": 103, "old_pos": 3, "new_pos": 4},
            {"skill_id": 104, "old_pos": 4, "new_pos": 2},
        ],
    })
    assert tr.team["my"][0].skills == [102, 104, 101, 103]

    # 3) 漏掉换宠包而由后排主动出招发现切宠时，同样应触发三类 Buff 生命周期
    tr.team["my"][0].buffs = {20010010: 1, 20580010: 1, 20230020: 1}
    tr.on_event({"kind": "skill_cast", "side": "my", "slot": 1, "skill_id": 7040370, "perform_type": 1})
    assert tr.active["my"] == 1
    assert tr.team["my"][0].buffs == {20580010: 1}
    assert tr.team["my"][1].buffs.get(20230020) == 1


def test_enemy_uncast_skills_never_revealed_and_nameless_buffs_hidden():
    tr = BattleTracker(db)
    en_pet = db.find_pet("岚鸟")
    my_pet = db.find_pet("火神")
    tr.on_event({
        "kind": "battle_enter",
        "my": [{"pet_id": my_pet.id, "name": my_pet.name, "max_hp": 420, "current_hp": 420, "skills": [7040370]}],
        "enemy": [{"pet_id": en_pet.id, "name": en_pet.name, "max_hp": 374, "current_hp": 374, "skills": [7040370, 7020780]}],
    })
    # 进场包/刷新包/替换包/换位包均不得把敌方未释放技能标为已确认
    tr.on_event({"kind": "skills_update", "side": "enemy", "slot": 0, "skills": [7040370, 7020780]})
    tr.on_event({"kind": "skill_replace", "side": "enemy", "slot": 0, "new_skill_id": 7020780, "pos": 1})
    tr.on_event({"kind": "skill_pos_change", "side": "enemy", "slot": 0, "moves": [{"skill_id": 7040370, "new_pos": 1}]})
    # 愿力大招 (7700014) 也不应占掉敌方常规 4 技能槽
    tr.on_event({"kind": "skill_cast", "side": "enemy", "slot": 0, "skill_id": 7700014, "perform_type": 1})
    assert tr.team["enemy"][0].skills == []
    assert tr.snapshot()["enemy_slots"] == []

    # 无名内部引擎 Buff (20010038 name=='') 不应出现在 HUD 可见列表
    tr.on_event({"kind": "effect_apply", "side": "enemy", "slot": 0, "effect_id": 20010038, "stack": 1})
    tr.on_event({"kind": "effect_apply", "side": "enemy", "slot": 0, "effect_id": 20580010, "stack": 1})
    vis_names = [b["name"] for b in tr.snapshot()["enemy"]["buffs"]]
    assert vis_names == ["冻结"]


def test_joint_nature_estimator_cross_stat_narrowing():
    en_pet = db.find_pet("火神")
    # 1) 实测满个体 1.2x 生命 -> 锁定 生命+（5 种性格），其余 5 维上限立刻从 1.2x 降至 1.0x
    hp_plus = st.calc_stat("hp", en_pet.race["hp"], 60, 1.2)
    est = st.NatureEstimator(en_pet.race)
    assert est.observe_max_hp(hp_plus) is True
    assert len(est.possible_natures) == 5
    spd_10_max = st.calc_stat("speed", en_pet.race["speed"], 60, 1.0)
    assert est.ranges()["speed"][1] == spd_10_max

    # 2) 实测物攻达到 1.2x 满个体 -> 锁定 +物攻（5 种性格），速度上限立刻从 1.2x 降至 1.0x
    est2 = st.NatureEstimator(en_pet.race)
    patk_12 = st.calc_stat("physicalAttack", en_pet.race["physicalAttack"], 60, 1.2)
    assert est2.observe_stat_values("physicalAttack", {patk_12}) is True
    assert len(est2.possible_natures) == 5
    assert est2.ranges()["speed"][1] == spd_10_max
    tag, tip = est2.summary()
    assert "+物攻(5)" == tag and "固执" in tip

    # 3) 矛盾观测（空交集）必须原子回滚，不能把候选集清空
    before_nats = set(est2.possible_natures)
    assert est2.observe_stat_values("speed", {99999}) is False
    assert est2.possible_natures == before_nats

    # 4) 未建模战斗 Buff (20010044: 全属性+50%, mods={}) 存在时应跳过反推
    tr = BattleTracker(db)
    my_pet = db.find_pet("迪莫")
    tr.on_event({
        "kind": "battle_enter",
        "my": [{"pet_id": my_pet.id, "name": my_pet.name, "max_hp": 400, "current_hp": 400,
                "stats": [400, 200, 250, 180, 180, 220], "skills": [7040370]}],
        "enemy": [{"pet_id": en_pet.id, "name": en_pet.name, "max_hp": st.calc_stat("hp", en_pet.race["hp"], 60, 1.0),
                   "current_hp": 300}],
    })
    before_ranges = {k: list(v) for k, v in tr.team["enemy"][0].ranges.items()}
    tr.on_event({"kind": "effect_apply", "side": "enemy", "slot": 0, "effect_id": 20010044, "stack": 1})
    tr.on_event({"kind": "damage", "target_side": "enemy", "target_slot": 0, "attacker_side": "my", "attacker_slot": 0,
                 "damage": 12, "hp_after": 288, "skill_id": 7040370})
    assert tr.team["enemy"][0].ranges == before_ranges


def test_arbitrary_level_temp_level_buffs_weather_and_deprecated_filter():
    from core.constants import WEATHER_NAMES

    # 1) 4 种新天气补全
    assert WEATHER_NAMES[15] == "永夜" and WEATHER_NAMES[16] == "流星"
    assert WEATHER_NAMES[17] == "流星雨" and WEATHER_NAMES[18] == "逆转传说"

    # 2) 废弃精灵过滤（避免搜“超能阿布”命中废弃 3169）
    abu_sp = db.find_pet("超能阿布")
    assert abu_sp is not None and abu_sp.id != 3169 and "已废弃" not in abu_sp.name
    assert all("已废弃" not in p.name for p in db.search_pets("超能阿布"))

    # 3) 任意等级六维公式（Lv60 恒等 + Lv80/Lv99 精确扩展）与 NatureEstimator.set_level
    abu = db.find_pet("阿布")
    assert st.calc_stat("hp", abu.race["hp"], 60, 1.0, level=60) == st.calc_stat("hp", abu.race["hp"], 60, 1.0)
    hp60 = st.calc_stat("hp", abu.race["hp"], 60, 1.2, level=60)
    atk60 = st.calc_stat("physicalAttack", abu.race["physicalAttack"], 60, 1.0, level=60)
    atk80 = st.calc_stat("physicalAttack", abu.race["physicalAttack"], 60, 1.0, level=80)
    assert atk80 > atk60
    est = st.NatureEstimator(abu.race, level=60)
    assert est.observe_max_hp(hp60) is True
    assert len(est.possible_natures) == 5
    est.set_level(80)
    assert len(est.possible_natures) == 5  # 升级后已收窄性格保留
    assert est.ranges()["physicalAttack"][1] == atk80

    # 4) 局内临时等级同步 + 圣龙斩威力加成 + 低于 80 级承伤加成不重复叠加
    my_pet = db.find_pet("火神")
    tr = BattleTracker(db)
    tr.on_event({
        "kind": "battle_enter", "round": 1,
        "my": [{"pet_id": my_pet.id, "name": my_pet.name, "level": 60, "max_hp": 420, "current_hp": 420,
                "stats": [420, 250, 200, 180, 180, 210], "skills": [7040370, 7050190]}],
        "enemy": [{"pet_id": abu_sp.id, "name": abu_sp.name, "level": 60, "max_hp": hp60, "current_hp": hp60}],
    })
    en = tr.team["enemy"][0]
    me = tr.team["my"][0]
    # 模拟圣龙的心愿特性 (200328) + 服务器同时下发 Buff 23000070：不应重复叠加成两次 +30%
    en.buffs[23000070] = 1
    pv_with_buff = tr._skill_preview(me, en, 7040370)
    # 去掉 Buff 23000070 后若特性为 200328 应仍生效一次 +30%；升级至 85 级后 23000070 失效
    tr.on_event({"kind": "level_change", "side": "enemy", "slot": 0, "level": 85})
    assert en.level == 85 and en.level_gained == 25
    pv_lv85 = tr._skill_preview(me, en, 7040370)
    assert pv_lv85["max"] < pv_with_buff["max"]  # 升至 85 级后不仅防御更高且 <80 级易伤消失

    # 5) 圣龙斩 (7000400) 按 level_gained * 20 提升威力
    sk_slz = db.get_skill(7000400)
    assert sk_slz is not None
    _, opts_slz, te_slz = tr._opts_with_traits(en, me, sk_slz)
    assert opts_slz["flatPowerBonus"] >= 500 and "圣龙斩+500" in te_slz.tags

    # 6) 新建模 Buff：冥龙之盾 (20111600 -50%)、剪影 (23000120 +20)、火系抗性 (28920010 仅降火伤不降水伤)
    en.buffs.clear()
    pv_fire_base = tr._skill_preview(me, en, 7040370)  # 火焰箭（火）
    pv_water_base = tr._skill_preview(me, en, 7050190)  # 水炮（水）
    en.buffs[28920010] = 1  # 火系系别抗性+20%
    pv_fire_res = tr._skill_preview(me, en, 7040370)
    pv_water_res = tr._skill_preview(me, en, 7050190)
    assert pv_fire_res["max"] < pv_fire_base["max"]
    assert pv_water_res["max"] == pv_water_base["max"]
    en.buffs.clear()
    en.buffs[20111600] = 1  # 冥龙之盾 -50%
    pv_shield = tr._skill_preview(me, en, 7040370)
    assert pv_shield["max"] < pv_fire_base["max"]
    en.buffs.clear()
    me.buffs[23000120] = 1  # 剪影 +20 威力
    pv_shadow = tr._skill_preview(me, en, 7040370)
    assert pv_shadow["min"] > pv_fire_base["min"]


def test_swift_speed_guard_and_defense_stance_clear_on_switch():
    tr = BattleTracker(db)
    my_pet = db.find_pet("火神")
    en_pet = db.find_pet("喵喵")
    en_pet2 = db.find_pet("岚鸟")
    tr.on_event({
        "kind": "battle_enter", "round": 1,
        "my": [{"pet_id": my_pet.id, "name": my_pet.name, "level": 60, "max_hp": 420, "current_hp": 420,
                "stats": [420, 250, 200, 180, 180, 260], "skills": [7040370]}],
        "enemy": [
            {"pet_id": en_pet.id, "name": en_pet.name, "level": 60, "max_hp": 350, "current_hp": 350},
            {"pet_id": en_pet2.id, "name": en_pet2.name, "level": 60, "max_hp": 374, "current_hp": 374},
        ],
    })
    # 1) 敌方用迅捷技能 翼击 (7150080, 表内 prio=5 但含“迅捷”) 先于我方高速出手 -> 不应误收窄敌方速度
    spd_before = list(tr.team["enemy"][0].ranges["speed"])
    tr.on_event({"kind": "skill_cast", "side": "enemy", "slot": 0, "skill_id": 7150080})
    tr.on_event({"kind": "skill_cast", "side": "my", "slot": 0, "skill_id": 7040370})
    assert tr.team["enemy"][0].ranges["speed"] == spd_before

    # 2) 防御姿态在同回合切宠或倒下时必须立即清除，避免新上场宠错误继承防御减伤
    tr.on_event({"kind": "round_start", "round": 2})
    tr.on_event({"kind": "skill_cast", "side": "enemy", "slot": 0, "skill_id": 7020780})  # 防御
    assert "enemy" in tr.defend_stance
    tr.on_event({"kind": "switch", "side": "enemy", "slot": 1})
    assert "enemy" not in tr.defend_stance and "enemy" not in tr.defending

    tr.on_event({"kind": "skill_cast", "side": "enemy", "slot": 1, "skill_id": 7020780})
    assert "enemy" in tr.defend_stance
    tr.on_event({"kind": "defeat", "side": "enemy", "slot": 1, "dead_type": 0})
    assert "enemy" not in tr.defend_stance and "enemy" not in tr.defending
