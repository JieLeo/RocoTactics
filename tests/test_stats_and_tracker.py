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

    # 1) 4 种新天气补全（18=霞光梦境，慢速先手）
    assert WEATHER_NAMES[15] == "永夜" and WEATHER_NAMES[16] == "流星"
    assert WEATHER_NAMES[17] == "流星雨" and WEATHER_NAMES[18] == "霞光梦境"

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


def test_20270101_weather18_forms_directional_protect_and_guards():
    # 1) 同名多形态搜索区分「本来的样子」与「永生的样子」，并过滤 >=6000 占位/PvE宠
    hits = db.search_pets("针叶巡林", limit=20)
    hit_ids = {p.id for p in hits}
    assert 3596 in hit_ids and 3722 in hit_ids
    assert db.get_pet(3596).types == ("草", "武") and db.get_pet(3722).types == ("草", "毒")
    assert all(p.id < 6000 for p in hits)
    assert all(p.id < 6000 for p in db.search_pets("", limit=60))

    # 2) 天气 18（霞光梦境）：速度慢的先行动，速度反推不等式自动反转
    my_pet = db.find_pet("火神")
    en_pet = db.find_pet("岚鸟")
    tr = BattleTracker(db)
    tr.on_event({
        "kind": "battle_enter", "round": 1, "weather": 18,
        "my": [{"pet_id": my_pet.id, "name": my_pet.name, "level": 60, "max_hp": 420, "current_hp": 420,
                "stats": [420, 250, 200, 180, 180, 200], "skills": [7040370, 7050190]}],
        "enemy": [{"pet_id": en_pet.id, "name": en_pet.name, "level": 60, "max_hp": 374, "current_hp": 374}],
    })
    assert tr.weather_id == 18 and tr.weather == "霞光梦境"
    # 敌方在霞光梦境下先于我方(spd=200)出手 -> 敌方速度应 <= 200
    tr.on_event({"kind": "skill_cast", "side": "enemy", "slot": 0, "skill_id": 7040370})
    tr.on_event({"kind": "skill_cast", "side": "my", "slot": 0, "skill_id": 7040370})
    assert tr.team["enemy"][0].ranges["speed"][1] <= 200

    # 3) 先手 Buff (21080174 priorityDelta=+1) 跳过速度反推
    tr2 = BattleTracker(db)
    tr2.on_event({
        "kind": "battle_enter", "round": 1,
        "my": [{"pet_id": my_pet.id, "name": my_pet.name, "level": 60, "max_hp": 420, "current_hp": 420,
                "stats": [420, 250, 200, 180, 180, 260], "skills": [7040370]}],
        "enemy": [{"pet_id": en_pet.id, "name": en_pet.name, "level": 60, "max_hp": 374, "current_hp": 374}],
    })
    tr2.team["enemy"][0].buffs[21080174] = 1
    spd0 = list(tr2.team["enemy"][0].ranges["speed"])
    tr2.on_event({"kind": "skill_cast", "side": "enemy", "slot": 0, "skill_id": 7040370})
    tr2.on_event({"kind": "skill_cast", "side": "my", "slot": 0, "skill_id": 7040370})
    assert tr2.team["enemy"][0].ranges["speed"] == spd0

    # 4) 结网 (20642540 ignoreResist) 使被抵抗(0.5x)技能按 1.0x 计算
    water_pet = db.find_pet("水灵")
    tr3 = BattleTracker(db)
    tr3.on_event({
        "kind": "battle_enter", "round": 1,
        "my": [{"pet_id": my_pet.id, "name": my_pet.name, "level": 60, "max_hp": 420, "current_hp": 420,
                "stats": [420, 250, 200, 180, 180, 210], "skills": [7040370, 7050190]}],
        "enemy": [{"pet_id": water_pet.id, "name": water_pet.name, "level": 60, "max_hp": 400, "current_hp": 400}],
    })
    me3, en3 = tr3.team["my"][0], tr3.team["enemy"][0]
    pv_res = tr3._skill_preview(me3, en3, 7040370)  # 火打水 0.5x
    assert pv_res["eff"] == 0.5
    me3.buffs[20642540] = 1  # 结网：无视系别抵抗
    pv_ign = tr3._skill_preview(me3, en3, 7040370)
    assert pv_ign["eff"] == 1.0 and pv_ign["min"] > pv_res["max"]
    me3.buffs.clear()

    # 5) 定向保护-火 (20111910 -20% 仅降火伤且切宠保留) + 与防御姿态不互相吞噬
    pv_fire0 = tr3._skill_preview(me3, en3, 7040370)
    pv_water0 = tr3._skill_preview(me3, en3, 7050190)
    en3.buffs[20111910] = 2  # 火系承伤 -40%
    assert tr3._skill_preview(me3, en3, 7040370)["max"] < pv_fire0["max"]
    assert tr3._skill_preview(me3, en3, 7050190)["max"] == pv_water0["max"]
    # 同回合敌方带共鸣拟态 (20110091) 且释放防御 (7020780 -70%) 时，反推应叠加两层减伤而非跳过防御减伤
    en3.buffs = {20110091: 1}
    tr3.on_event({"kind": "skill_cast", "side": "enemy", "slot": 0, "skill_id": 7020780})
    sk_fire = db.get_skill(7040370)
    true_def = st.calc_stat("physicalDefense", water_pet.race["physicalDefense"], 40, 1.0)
    obs = dmg.damage(
        250, true_def, sk_fire.power, 0.5, True,
        {"attackerLevel": 60, "damageMultiplierPercents": [-80.0, -70.0]},
    )["min"]
    assert obs > 0
    tr3.on_event({"kind": "damage", "target_side": "enemy", "target_slot": 0, "attacker_side": "my", "attacker_slot": 0,
                  "damage": obs, "hp_after": 400 - obs, "skill_id": 7040370})
    assert en3.ranges["physicalDefense"][0] <= true_def <= en3.ranges["physicalDefense"][1]

    # 6) 相位移动 (7070270 额外减伤) 与变威力技能守卫：
    #    未烘焙动态技跳过反推，已烘焙配对 应对！技（如偷袭/愿力冲击）仍正常反推
    assert BattleTracker._defense_reduction_info(db.get_skill(7070270)) == (None, False)
    for var_sid in (7030690, 7140380, 7180480, 7190570, 7100410, 7040730, 7020440, 7130151):
        assert tr3._is_variable_power_skill(db.get_skill(var_sid)) is True
    for fixed_sid in (7020490, 7020491, 7700001, 7700101, 7040370):
        assert tr3._is_variable_power_skill(db.get_skill(fixed_sid)) is False

    # 7) 多个独立 damageTakenPercent Buff（如 共鸣拟态 -80% + 定向保护 -20%）独立连乘，不相加变成 0 伤免疫
    en3.buffs = {20110091: 1, 20111910: 1}  # 共鸣拟态 -80% + 定向保护-火 -20%
    _, opts_multi, _ = tr3._opts_with_traits(me3, en3, sk_fire)
    assert sorted(opts_multi["damageMultiplierPercents"]) == [-80.0, -20.0]
    assert tr3._skill_preview(me3, en3, 7040370)["min"] > 0

    # 8) 全量同步后已删除的旧占位宠（如 4116 伊莎贝拉）已被清理，find_pet 直接命中正式版
    assert db.get_pet(4116) is None
    ysbl = db.find_pet("伊莎贝拉")
    assert ysbl is not None and ysbl.id in (5074, 5077)

    # 9) 敌方先后释放 防御(7020780) 与 应对！防御(7020781) 归并为同一技能槽，不占 2 格；
    #    风隐(7150270, prio=3) 也能正常记入已暴露槽位
    en3.skills.clear()
    tr3.on_event({"kind": "skill_cast", "side": "enemy", "slot": 0, "skill_id": 7020781})
    tr3.on_event({"kind": "skill_cast", "side": "enemy", "slot": 0, "skill_id": 7020780})
    tr3.on_event({"kind": "skill_cast", "side": "enemy", "slot": 0, "skill_id": 7150270})
    assert en3.skills == [7020780, 7150270]

    # 10) 扬尘(7080450) 固定 80 威力不误判变威力，且沙暴(weather=6) 下先手+1 跳过速度反推
    sk_yc = db.get_skill(7080450)
    assert tr3._is_variable_power_skill(sk_yc) is False
    tr3.weather_id = 6
    assert tr3._effective_priority(sk_yc) == 6
    tr3.weather_id = 0
    assert tr3._effective_priority(sk_yc) == 5

    # 11) 圣龙斩(7000400) 在 level_gained > 0 时 _skill_preview 输出真实伤害区间而非“变化技能”
    me3.level_gained = 20
    pv_slz = tr3._skill_preview(me3, en3, 7000400)
    assert pv_slz["min"] > 0 and pv_slz.get("text") != "变化技能"


def test_counter_attack_dual_preview():
    """应对类攻击技能预览同时输出正常伤害与应对伤害，并排除非当回合增威技能。"""
    db = RocoDatabase()
    tr = BattleTracker(db)
    tr.set_pet("my", 0, db.find_pet("火神"))
    tr.set_pet("enemy", 0, db.find_pet("火神"))
    tr.set_active("my", 0)
    tr.set_active("enemy", 0)
    me, en = tr.active_pet("my"), tr.active_pet("enemy")

    # 1) 独立烘焙威力对：偷袭 (85 -> 255, 3x) & 愿力冲击 (80 -> 200, 2.5x)
    pv_sneak = tr._skill_preview(me, en, 7020490)
    assert pv_sneak["min"] > 0 and "counter" in pv_sneak
    assert pv_sneak["counter"]["min"] >= pv_sneak["min"] * 2.95
    assert pv_sneak["counter"]["max"] >= pv_sneak["max"] * 2.95

    pv_wish = tr._skill_preview(me, en, 7700001)
    assert "counter" in pv_wish
    assert pv_wish["counter"]["min"] >= pv_wish["min"] * 2.45

    # 2) 应对无视系别抵抗：虫击 (90 -> 180) 打火系正常 0.5x，应对 1.0x（约 4x 伤害）
    pv_bug = tr._skill_preview(me, en, 7130150)
    assert pv_bug["eff"] == 0.5
    assert pv_bug["counter"]["eff"] == 1.0 and pv_bug["counter"].get("ignore_resist") is True
    assert pv_bug["counter"]["min"] >= pv_bug["min"] * 3.9

    # 3) 应对连击/追击次数翻倍：连续爪击 (2->4)、追打 (1->3)、散手 (2->6)、玫瑰斩 (1->2)
    pv_claw = tr._skill_preview(me, en, 7020460)
    assert pv_claw.get("hits") == 2 and pv_claw["counter"].get("hits") == 4
    assert pv_claw["counter"]["min"] == pv_claw["min"] * 2

    pv_chase = tr._skill_preview(me, en, 7020470)
    assert pv_chase.get("hits") is None and pv_chase["counter"].get("hits") == 3
    assert pv_chase["counter"]["min"] == pv_chase["min"] * 3

    pv_sanshou = tr._skill_preview(me, en, 7140070)
    assert pv_sanshou.get("hits") == 2 and pv_sanshou["counter"].get("hits") == 6
    assert pv_sanshou["counter"]["min"] == pv_sanshou["min"] * 3

    pv_rose = tr._skill_preview(me, en, 7140390)
    assert pv_rose["counter"].get("hits") == 2
    assert pv_rose["counter"]["min"] == pv_rose["min"] * 2

    # 4) 仅应对时造成敌方伤害：硬门 (变化 -> 90物伤) & 灾厄 (对己 -> 180物伤)
    pv_ym = tr._skill_preview(me, en, 7140180)
    assert pv_ym.get("min") is None and pv_ym["text"] == "变化技能"
    assert pv_ym["counter"]["min"] > 0

    pv_ze = tr._skill_preview(me, en, 7180140)
    assert pv_ze.get("min") is None and pv_ze["text"] == "对己"
    assert pv_ze["counter"]["min"] > 0

    # 5) 未烘焙当回合增威与条件层数：友谊满溢 (+100%)、鸩毒 (无中毒无双值 / 有中毒按层数拉开)
    pv_friend = tr._skill_preview(me, en, 7021230)
    assert "counter" in pv_friend and pv_friend["counter"]["min"] >= pv_friend["min"] * 1.95

    pv_poison0 = tr._skill_preview(me, en, 7120220)
    assert "counter" not in pv_poison0
    en.buffs[20070010] = 2
    pv_poison2 = tr._skill_preview(me, en, 7120220)
    assert "counter" in pv_poison2 and pv_poison2["min"] > pv_poison0["min"]
    assert pv_poison2["counter"]["min"] > pv_poison2["min"] * 1.5
    en.buffs.clear()

    # 6) 非应对技与非当回合应对效果不得出现双伤害
    for sid in (7040370, 7040220, 7090140, 7110450, 7040730):
        assert "counter" not in tr._skill_preview(me, en, sid), f"unexpected counter for {sid}"

    # 7) 敌方威胁榜应纳入应对峰值伤害（含硬门）
    en.skills = [7140180, 7020490]
    threats = tr._threats(en, me)
    assert [t["id"] for t in threats] == [7020490, 7140180]


def test_indirect_end_of_round_and_starfall_reconstruct():
    """回合末毒/烧/寄生/再生/陨落/双向光速/复方汤剂/引电预警 + 星陨印记引爆与重组追伤。"""
    db = RocoDatabase()
    tr = BattleTracker(db)
    # 我方火神（火） vs 敌方水蓝蓝/草系目标便于校验系别克制与免疫
    grass_pet = next(p for p in db.pets.values() if db.is_playable_pet(p) and p.types == ("草",))
    poison_pet = next(p for p in db.pets.values() if db.is_playable_pet(p) and "毒" in p.types)
    tr.set_pet("my", 0, db.find_pet("火神"))
    tr.set_pet("enemy", 0, grass_pet)
    tr.set_active("my", 0)
    tr.set_active("enemy", 0)
    me, en = tr.active_pet("my"), tr.active_pet("enemy")
    en.max_hp = en.cur_hp = 300
    me.max_hp = me.cur_hp = 300

    # 1) 中毒 (3%×毒克制) + 灼烧 (2%×火克制) 打单草系均为 ×2
    en.buffs[20070010] = 2  # 2层中毒：300 * 0.03 * 2 * 2.0 = 36
    en.buffs[20070020] = 3  # 3层灼烧：300 * 0.02 * 3 * 2.0 = 36
    en.buffs[20050010] = 2  # 草系免疫寄生 → 0
    en.buffs[20011586] = 1  # 引电 1 层：草抗电 0.5x → 300 * 0.25 * 0.5 = 37
    eor = tr._end_of_round_summary(en, me)
    assert eor is not None and not eor["blocked"]
    assert eor["dot_total"] == 72 and eor["net"] == -72 and eor["hp_after"] == 228
    assert eor["electric"] == {"stacks": 1, "burst": 37, "eff": 0.5}

    # 2) 毒系免疫普通中毒 (20070010)，但中毒印记 (20070011) 仍按毒系克制生效
    tr.set_pet("enemy", 1, poison_pet)
    tr.set_active("enemy", 1)
    en_p = tr.active_pet("enemy")
    en_p.max_hp = en_p.cur_hp = 400
    en_p.buffs[20070010] = 3
    assert tr._end_of_round_summary(en_p, me) is None
    en_p.buffs[20070011] = 2  # 毒印记 2 层
    eor_p = tr._end_of_round_summary(en_p, me)
    assert eor_p is not None and eor_p["dot_total"] == int(400 * 0.03 * 2 * db.effectiveness("毒", en_p.pet.types))

    # 3) 寄生吸血：火神非草系吃寄生，对手回等量血；且火神免疫灼烧
    tr.set_active("enemy", 0)
    en.buffs = {20070010: 2, 20070020: 3, 20011586: 1}  # 重新挂上毒2/烧3/引电1（切宠会清理临时毒烧并继承场地印记）
    me.buffs[20050010] = 3  # 300 * 0.02 * 3 = 18
    me.buffs[20070020] = 5  # 火系免疫灼烧 → 0
    my_eor = tr._end_of_round_summary(me, en)
    assert my_eor is not None and my_eor["dot_total"] == 18
    en_eor_with_leech = tr._end_of_round_summary(en, me)
    assert en_eor_with_leech["heal_total"] == 18 and en_eor_with_leech["net"] == 18 - 72

    # 4) 陨落 (200241) 屏蔽双方回合末效果；双向光速 (200095) 双倍触发；复方汤剂 (200186) 中毒+1次
    yunluo_pet = next(p for p in db.pets.values() if p.trait_id == 200241)
    tr.set_pet("my", 1, yunluo_pet)
    tr.set_active("my", 1)
    eor_blk = tr._end_of_round_summary(en, tr.active_pet("my"))
    assert eor_blk is not None and eor_blk["blocked"] is True and eor_blk["net"] == 0 and eor_blk["electric"] is not None

    twoway_pet = next(p for p in db.pets.values() if p.trait_id == 200095)
    tr.set_pet("my", 2, twoway_pet)
    tr.set_active("my", 2)
    en.buffs = {20070010: 2, 20070020: 4}  # 毒2(36×2=72) + 烧4(第1次48 + 衰减一半后2层24 = 72) = 144
    eor_2x = tr._end_of_round_summary(en, tr.active_pet("my"))
    assert eor_2x is not None and eor_2x["dot_total"] == 144

    potion_pet = next(p for p in db.pets.values() if p.trait_id == 200186)
    tr.set_pet("my", 3, potion_pet)
    tr.set_active("my", 3)
    en.buffs = {20070010: 2}  # 复方汤剂：中毒触发 2 次 (36×2=72)
    eor_pot = tr._end_of_round_summary(en, tr.active_pet("my"))
    assert eor_pot is not None and eor_pot["dot_total"] == 72

    tr.set_active("my", 0)
    me.buffs.clear()
    en.buffs.clear()

    # 5) 星陨印记 (20940010, 5层 → P = 25 + 120 - 24 = 121 幻系)：
    #    非幻系技能引爆并附带 extra；幻系技能不引爆；多维击打按 1+5=6 连击计算；引力偏转应对触发星陨
    en.buffs[20940010] = 5
    pv_fire = tr._skill_preview(me, en, 7040370)  # 火焰箭（火）→ 引爆
    assert "extra" in pv_fire
    assert pv_fire["extra"]["items"][0]["kind"] == "starfall"
    assert pv_fire["extra"]["items"][0]["stacks"] == 5
    assert pv_fire["extra"]["total_min"] == pv_fire["min"] + pv_fire["extra"]["min"]
    assert pv_fire["extra"]["total_max"] == pv_fire["max"] + pv_fire["extra"]["max"]

    pv_phan = tr._skill_preview(me, en, 7190220)  # 空间压迫（幻）→ 不引爆
    assert "extra" not in pv_phan

    pv_multi = tr._skill_preview(me, en, 7190260)  # 多维击打（幻）→ 1+5=6连击，不引爆
    assert "extra" not in pv_multi and pv_multi.get("hits") == 6

    pv_grav = tr._skill_preview(me, en, 7190520)  # 引力偏转 → 应对时魔法幻系触发星陨
    assert pv_grav.get("min") is None and "counter" in pv_grav
    assert pv_grav["counter"]["min"] > 0 and "5层星陨" in pv_grav["counter"].get("note", "")

    # 6) 重组 (20642030 = +100% 幻系) + 含结算必杀判定
    en.buffs.clear()
    me.buffs[20642030] = 1
    pv_rc = tr._skill_preview(me, en, 7040370)
    assert "extra" in pv_rc and pv_rc["extra"]["items"][0]["kind"] == "reconstruct"
    me.buffs.clear()

    # 设定敌方当前血量刚好比直伤下界高 15，但挂有 2 层中毒 (-36) → 触发「含结算必杀」
    pv_base = tr._skill_preview(me, en, 7040370)
    en.cur_hp = pv_base["min"] + 15
    en.buffs[20070010] = 2  # -36
    pv_with_eor = tr._skill_preview(me, en, 7040370, tgt_eor_net=-36)
    assert pv_with_eor["ko"] != "必杀" and pv_with_eor.get("eor_ko") == "含结算必杀"

    # 7) 间接伤害包（source_id 为中毒/星陨 Buff ID）绝不污染对手面板反推
    old_ranges = dict(en.ranges)
    tr.on_event({"kind": "damage", "target_side": "enemy", "target_slot": 0,
                 "attacker_side": "my", "attacker_slot": 0,
                 "damage": 36, "hp_after": en.cur_hp - 36, "skill_id": 20070010})
    tr.on_event({"kind": "damage", "target_side": "enemy", "target_slot": 0,
                 "attacker_side": "my", "attacker_slot": 0,
                 "damage": 120, "hp_after": max(1, en.cur_hp - 156), "skill_id": 20940010})
    assert en.ranges == old_ranges

    # 8) 免疫直伤目标（麦香驼免疫能耗<=2）挂星陨+中毒时不得误报星陨引爆或含结算必杀；观星/坠星按星陨层数增威
    camel = next(p for p in db.pets.values() if p.trait_id == 200266)
    tr.set_pet("enemy", 2, camel)
    tr.set_active("enemy", 2)
    en_c = tr.active_pet("enemy")
    en_c.cur_hp = 20
    en_c.buffs = {20940010: 5, 20070010: 3}
    pv_imm = tr._skill_preview(me, en_c, 7040370, tgt_eor_net=-50)
    assert pv_imm["ko"] == "免疫" and "extra" not in pv_imm and "eor_ko" not in pv_imm

    guanxing_pet = next(p for p in db.pets.values() if p.trait_id == 200106)
    tr.set_pet("my", 4, guanxing_pet)
    tr.set_active("my", 4)
    tr.set_active("enemy", 0)
    en.buffs.clear()
    pv_gx0 = tr._skill_preview(tr.active_pet("my"), en, 7080130)  # 地刺（地）
    en.buffs[20940010] = 3
    pv_gx3 = tr._skill_preview(tr.active_pet("my"), en, 7080130)
    assert pv_gx3["min"] > pv_gx0["min"] * 1.5 and any("观星+60%" in t for t in pv_gx3["traits"])
