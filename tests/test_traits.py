"""被动特性（顺风/展翅/勇敢/小光/免疫等）与全项目修复项回归测试。"""
from core import damage as dmg
from core import stats as st
from core import traits as trt
from core.battle_tracker import BattleTracker, PetState
from core.database import RocoDatabase

db = RocoDatabase()


def test_all_325_pet_traits_exist_in_db():
    tids = {p.trait_id for p in db.pets.values() if p.trait_id}
    assert len(tids) >= 300
    for tid in tids:
        sk = db.get_trait(tid)
        assert sk is not None and sk.name, f"missing trait {tid}"


def test_shunfeng_tailwind_preview_and_narrow():
    """岚鸟(顺风, 200124)：先手威力+50%，后手不加成，速度待定时给双分支区间；实测先手反推能还原真实物攻。"""
    lanniao = db.find_pet("岚鸟")  # trait_id=200124 顺风
    huoshen = db.find_pet("火神")
    assert db.get_trait(lanniao.trait_id).name == "顺风"

    tr = BattleTracker(db)
    # 场景 1：我方慢于对手（对手岚鸟必先手）-> 顺风+50% 必触发
    tr.on_event({
        "kind": "battle_enter", "round": 1,
        "my": [{"pet_id": huoshen.id, "name": huoshen.name, "level": 60, "max_hp": 420, "current_hp": 420,
                "stats": [420, 285, 130, 196, 155, 150], "skills": [7040370]}],
        "enemy": [{"pet_id": lanniao.id, "name": lanniao.name, "level": 60, "max_hp": 374, "current_hp": 374}],
    })
    en = tr.active_pet("enemy")
    me = tr.active_pet("my")
    sk = db.find_skill("俯冲猛击") or db.find_skill("闪击")
    assert sk is not None
    # 强制设对手物攻精确为 260、速度 250 (> 我方 150)
    en.ranges["physicalAttack"] = [260, 260]
    en.ranges["speed"] = [250, 250]
    pv_fast = tr._skill_preview(en, me, sk.id)
    exp_fast = dmg.damage(260, 196, sk.power, db.effectiveness(sk.element, me.types), sk.element in en.types,
                          {"attackerLevel": 60, "effectivePowerPercent": 50})["min"]
    assert pv_fast["min"] == exp_fast and "顺风+50%" in pv_fast["traits"]

    # 场景 2：我方快于对手（岚鸟必后手）-> 顺风不触发
    en.ranges["speed"] = [100, 100]
    pv_slow = tr._skill_preview(en, me, sk.id)
    exp_slow = dmg.damage(260, 196, sk.power, db.effectiveness(sk.element, me.types), sk.element in en.types,
                          {"attackerLevel": 60})["min"]
    assert pv_slow["min"] == exp_slow and not pv_slow["traits"]
    assert exp_fast > exp_slow

    # 场景 3：速度待定 -> 预览覆盖 [后手伤害, 先手顺风伤害]
    en.ranges["speed"] = [120, 220]
    pv_mid = tr._skill_preview(en, me, sk.id)
    assert pv_mid["min"] == exp_slow and pv_mid["max"] == exp_fast

    # 场景 4：实测岚鸟先手出手打出顺风伤害，反推应准确命中真实物攻 260（不被 1.5 倍扭曲）
    en.ranges["physicalAttack"] = [150, 320]
    tr.on_event({"kind": "round_start", "round": 2})
    tr.on_event({"kind": "skill_cast", "side": "enemy", "slot": 0, "skill_id": sk.id})
    tr.on_event({"kind": "damage", "target_side": "my", "target_slot": 0,
                 "attacker_side": "enemy", "attacker_slot": 0,
                 "damage": exp_fast, "hp_after": 420 - exp_fast, "skill_id": sk.id})
    lo, hi = en.ranges["physicalAttack"]
    assert lo <= 260 <= hi and (hi - lo) <= 5


def test_spread_wings_type_conversion_and_vulnerable():
    """展翅(200127)：普通系技能转为翼系（改克制/本系），守方后手承伤+25%。"""
    pet_zw = next(p for p in db.pets.values() if p.trait_id == 200127)
    att = PetState("my", 0, pet_zw.id, pet_zw.name, 60, pet_zw.types, pet_zw, 400, 400)
    tgt_grass = db.find_pet("喵喵")
    tgt = PetState("enemy", 0, tgt_grass.id, tgt_grass.name, 60, tgt_grass.types, tgt_grass, 350, 350)
    normal_sk = db.find_skill("抓挠")
    assert normal_sk.element == "普通"
    te = trt.eval_traits(att, tgt, normal_sk, db, acted_first=True)
    assert te.move_element == "翼" and "展翅→翼" in te.tags
    assert db.effectiveness(te.move_element, tgt.types) == 2.0  # 翼克草

    # 展翅作为守方、攻方先手 -> 易伤 +25%
    te_def = trt.eval_traits(tgt, att, normal_sk, db, acted_first=True)
    assert 25.0 in te_def.dmg_mult_percents


def test_core_fixes_buff_stacks_adaptive_preplay_defense_skillid():
    from capture.rkpp_adapter import _norm_skill_id

    # 1. 7 位末尾 00 技能不被误除 100，9 位放大 ID 正常除 100
    assert _norm_skill_id(7020400) == 7020400
    assert _norm_skill_id(704037000) == 7040370
    assert db.get_skill(7020400).name == "迫近攻击"

    # 2. 愿力冲击自动识别为 adaptive 并能计算伤害
    wish = db.get_skill(7700001)
    assert wish.category == "adaptive" and wish.power == 80

    # 3. Buff 多层叠加（2 层物攻+10% = +20%）
    tr = BattleTracker(db)
    tr.set_pet("my", 0, db.find_pet("火神"))
    tr.set_pet("enemy", 0, db.find_pet("岚鸟"))
    tr.on_event({"kind": "effect_apply", "side": "my", "slot": 0, "effect_id": 20010010, "stack": 2})
    assert tr._buff_pct(tr.active_pet("my"), "phyAtkPercent") == 20.0

    # 4. 0x13F3 preplay 不写入对手技能槽、不触发速度推断
    tr.on_event({"kind": "skill_cast", "side": "enemy", "slot": 0, "skill_id": 7040370, "is_preplay": True})
    assert tr.active_pet("enemy").skills == [] and tr.casts == []

    # 5. 目标使用固定减伤应对防御（如 防御 70%）时：带入 -70% 乘区准确反推对手防御，
    #    而使用 100% 减伤（无畏之心）或 血气锁 1 血 时安全跳过不误锁
    en = tr.active_pet("enemy")
    me = tr.active_pet("my")
    me.buffs.clear()
    en.ranges["physicalDefense"] = list(st.stat_bounds("physicalDefense", en.pet.race["physicalDefense"])[::2])
    en.estimator = st.NatureEstimator(en.pet.race, level=60)
    en.ranges = en.estimator.ranges()
    sk_fire = db.get_skill(7040370)  # 火焰箭（火，物攻）
    true_def = st.calc_stat("physicalDefense", en.pet.race["physicalDefense"], 60, 1.0)
    atk_val = me.known["physicalAttack"]
    eff = db.effectiveness(sk_fire.element, en.types)
    stab = sk_fire.element in me.types
    obs_def_70 = dmg.damage(atk_val, true_def, sk_fire.power, eff, stab,
                            {"attackerLevel": 60, "damageMultiplierPercents": [-70.0]})["min"]
    before_span = en.ranges["physicalDefense"][1] - en.ranges["physicalDefense"][0]
    def_sk = db.get_skill(7020780)  # 防御：减伤70%
    tr.on_event({"kind": "round_start", "round": 1})
    tr.on_event({"kind": "skill_cast", "side": "enemy", "slot": 0, "skill_id": def_sk.id})
    tr.on_event({"kind": "damage", "target_side": "enemy", "target_slot": 0,
                 "attacker_side": "my", "attacker_slot": 0,
                 "damage": obs_def_70, "hp_after": 350, "skill_id": sk_fire.id})
    lo_d, hi_d = en.ranges["physicalDefense"]
    assert lo_d <= true_def <= hi_d and (hi_d - lo_d) < before_span

    # 血气 (7020800) 触发锁 1 血 (hp_after==1) 跳过反推，避免截断伤害误收束
    before_xueqi = list(en.ranges["physicalDefense"])
    tr.on_event({"kind": "round_start", "round": 2})
    tr.on_event({"kind": "skill_cast", "side": "enemy", "slot": 0, "skill_id": 7020800})
    tr.on_event({"kind": "damage", "target_side": "enemy", "target_slot": 0,
                 "attacker_side": "my", "attacker_slot": 0,
                 "damage": 12, "hp_after": 1, "skill_id": sk_fire.id})
    assert en.ranges["physicalDefense"] == before_xueqi

    # 6. 跨局 reset 清空 _speed_done_round
    tr._speed_done_round = 1
    tr.reset()
    assert tr._speed_done_round is None
