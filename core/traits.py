"""宠物被动特性战斗修正引擎（轻量、确定性、覆盖核心直接增伤/改威力/改系/减伤/免疫特性）。

说明：
- 会挂属性 Buff 的特性（如火神「助燃」、迪莫「最好的伙伴」、恶魔狼「悲悯」等）在实战中
  由服务器通过 BPT_BUFF_CHANGE 下发对应 Buff，已由 Buff 乘区自动生效；
- 本模块专门处理**不挂常驻 Buff、出招/结算瞬间生效**的直接修正特性（如岚鸟「顺风」、展翅、勇敢等）。
"""
from __future__ import annotations

from dataclasses import dataclass, field


# 依赖无法观测信息（血脉、对手后排携带数等）导致单次伤害反推可能失真的特性 ID
UNCERTAIN_NARROW_TRAITS = frozenset({
    200192,  # 绒粉星光（看敌方血脉）
    200193,  # 月光审判（看首领血脉）
    200285,  # 天通地明（看污染血脉）
    200117, 280040,  # 冰钻 / 烈冰钻（看敌方总能耗）
    200121,  # 迟滞（看己方其他精灵技能系别）
    200251,  # 血型吸引（看敌方携带系别数）
    200010,  # 聚魔（看己方历史用过魔攻的精灵数）
    200153, 280037,  # 蒸汽膨胀 / 蒸汽革命
    200172, 200178, 200181,  # 定向精炼 / 身经百练 / 拨浪鼓
    200148, 200247, 200312, 200337,  # 斗技 / 圣火骑士 / 光度换算 / 剪影
    298073, 298081,  # 扭曲的愿望 / 愤怒的圣龙（特殊大幅等级/状态跃迁）
})

# 需要知道先后手顺序才能决定是否触发的特性
ORDER_DEPENDENT_TRAITS = frozenset({
    200124,  # 顺风（攻方先手威力+50%）
    280023,  # 破空（攻方先手威力+75%）
    200127,  # 展翅（守方后手承伤+25%）
})

# 会动态赋予“迅捷（先手+1）”或未建模局内速度加成的特性（同回合跳过速度反推以免误排性格）
UNCERTAIN_SPEED_TRAITS = frozenset({
    200093, 288034,  # 起飞加速（首次使用技能获得迅捷）
    200129, 288061,  # 快锤（能耗<3 技能获得迅捷）
    200173, 270001, 288099,  # 暴食（龙系技能获得迅捷）
    200211, 288125,  # 飓风（与友方翼系相同技能获得迅捷）
    200234, 288145,  # 翼轴（1号位技能获得迅捷）
    280029, 281001, 288232,  # 相争（首次使用技能获得迅捷）
    200243, 289101,  # 变形活画（敌方每层增益速度+5/+2）
    280040,  # 烈冰钻（敌方总能耗>15 速度+75）
})


@dataclass
class TraitEffect:
    move_element: str
    effective_power_pct: float = 0.0
    flat_power_bonus: float = 0.0
    atk_mod_override: float | None = None
    def_mod_override: float | None = None
    def_mod_delta: float = 0.0
    dmg_mult_percents: list[float] = field(default_factory=list)
    def_indep_mult: float = 1.0
    tags: list[str] = field(default_factory=list)
    uncertain_for_narrow: bool = False


def is_order_dependent(att_trait_id: int, tgt_trait_id: int) -> bool:
    return att_trait_id in (200124, 280023) or tgt_trait_id == 200127


def _positive_buff_stacks(ps, db) -> int:
    total = 0
    for bid, n in ps.buffs.items():
        mods = db.buff_mods(bid)
        if any(isinstance(v, (int, float)) and v > 0 for k, v in mods.items()
               if k in ("phyAtkPercent", "magAtkPercent", "phyDefPercent", "magDefPercent",
                        "speedPercent", "speedFlat", "flatPowerBonus", "powerPercent")):
            total += max(1, int(n))
    return total


def eval_traits(
    att,
    tgt,
    sk,
    db,
    *,
    acted_first: bool | None = None,
    last_round_elements: set[str] | None = None,
    atk_mod_pct: float = 0.0,
    def_mod_pct: float = 0.0,
    effectiveness_fn=None,
) -> TraitEffect:
    """计算攻防双方被动特性对本次技能的影响。"""
    at = att.pet.trait_id if att and att.pet else 0
    dt = tgt.pet.trait_id if tgt and tgt.pet else 0
    elem = sk.element
    eff = TraitEffect(move_element=elem)
    if at in UNCERTAIN_NARROW_TRAITS or dt in UNCERTAIN_NARROW_TRAITS:
        eff.uncertain_for_narrow = True

    # ---- 1. 攻方属性转换特性（必须最先执行，影响克制与本系） ----
    if at == 200127 and elem == "普通":  # 展翅：普通系变为翼系
        elem = "翼"
        eff.move_element = elem
        eff.tags.append("展翅→翼")

    # ---- 2. 攻方威力/增伤特性 ----
    if at == 200124:  # 顺风：若先于敌方攻击，本次技能威力+50%
        if acted_first is True:
            eff.effective_power_pct += 50.0
            eff.tags.append("顺风+50%")
    elif at == 280023:  # 破空：若先于敌方攻击，本次技能威力+75%
        if acted_first is True:
            eff.effective_power_pct += 75.0
            eff.tags.append("破空+75%")
    elif at == 200065:  # 生命戏法：攻击技能威力+100%
        eff.effective_power_pct += 100.0
        eff.tags.append("生命戏法+100%")
    elif at in (200075, 280009):  # 目空 / 夺目：非光系技能威力+25%
        if elem != "光":
            eff.effective_power_pct += 25.0
            eff.tags.append(("目空" if at == 200075 else "夺目") + "+25%")
    elif at in (200077, 289104):  # 勇敢：能耗>3威力+40%
        if sk.cost > 3:
            eff.effective_power_pct += 40.0
            eff.tags.append("勇敢+40%")
    elif at in (200088, 280004):  # 挺起胸脯 / 国王的威严：能耗==1威力+50%
        if sk.cost == 1:
            eff.effective_power_pct += 50.0
            eff.tags.append(("挺起胸脯" if at == 200088 else "威严") + "+50%")
    elif at == 200086:  # 蛰伏：攻击生命小于自身的精灵时威力+50%
        if att.cur_hp and tgt.cur_hp and tgt.cur_hp < att.cur_hp:
            eff.effective_power_pct += 50.0
            eff.tags.append("蛰伏+50%")
    elif at in (200098, 280034):  # 共鸣 / 齐鸣：虫鸣威力+20
        if sk.name == "虫鸣":
            eff.flat_power_bonus += 20.0
            eff.tags.append("共鸣+20")
    elif at == 200267:  # 涂鸦：非本系技能威力+50%
        att_types = getattr(att, "all_types", att.types)
        if elem not in att_types:
            eff.effective_power_pct += 50.0
            eff.tags.append("涂鸦+50%")
    elif at == 200120 and elem == "地":  # 冻土：每携带1个冰系技能，地系威力+10%
        if att.skills:
            ice_cnt = sum(1 for sid in att.skills if (db.get_skill(sid) and db.get_skill(sid).element == "冰"))
            if ice_cnt:
                eff.effective_power_pct += 10.0 * ice_cnt
                eff.tags.append(f"冻土+{10 * ice_cnt}%")
        else:
            eff.uncertain_for_narrow = True
    elif at == 200228:  # 向心力：1/2号位技能威力+30
        if att.skills and sk.id in att.skills[:2]:
            eff.flat_power_bonus += 30.0
            eff.tags.append("向心力+30")
    elif at in (200243, 289101):  # 变形活画：敌方每有1层增益，威力+10%
        stks = _positive_buff_stacks(tgt, db)
        if stks:
            eff.effective_power_pct += 10.0 * stks
            eff.tags.append(f"变形活画+{10 * stks}%")
    elif at == 200315 and elem == "虫":  # 热成像：上回合有火系技能，虫系威力+100%
        if last_round_elements and "火" in last_round_elements:
            eff.effective_power_pct += 100.0
            eff.tags.append("热成像+100%")
    elif at == 200316 and elem == "冰":  # 冷光源：上回合有翼系技能，冰系威力+100%
        if last_round_elements and "翼" in last_round_elements:
            eff.effective_power_pct += 100.0
            eff.tags.append("冷光源+100%")
    elif at == 200276:  # 小光：无视敌方防御属性增益
        if def_mod_pct > 0:
            eff.def_mod_override = 0.0
            eff.tags.append("小光无视防+")

    # ---- 2b. 特殊技能动态威力（圣龙斩：战斗中每提升1级威力+20） ----
    if sk.id in (7000399, 7000400):
        lv_gained = max(0, int(getattr(att, "level_gained", 0) or 0))
        if lv_gained > 0:
            bonus = 20.0 * lv_gained
            eff.flat_power_bonus += bonus
            eff.tags.append(f"圣龙斩+{int(bonus)}")

    # ---- 3. 守方减伤/增伤/免疫特性 ----
    if dt == 200276:  # 小光（守方）：无视敌方攻击属性增益
        if atk_mod_pct > 0:
            eff.atk_mod_override = 0.0
            eff.tags.append("小光无视攻+")
    elif dt == 200127:  # 展翅（守方）：后于敌方行动，受到的伤害+25%
        if acted_first is True:
            eff.dmg_mult_percents.append(25.0)
            eff.tags.append("展翅易伤+25%")
    elif dt == 200268:  # 绝对秩序：受到非敌方系别技能攻击时伤害-50%
        att_types = getattr(att, "all_types", att.types)
        if elem not in att_types:
            eff.dmg_mult_percents.append(-50.0)
            eff.tags.append("绝对秩序-50%")
    elif dt == 200286:  # 狂欢开始：受到的克制伤害+25%
        tgt_types = getattr(tgt, "all_types", tgt.types)
        eff_mult = effectiveness_fn(elem, tgt_types) if effectiveness_fn else db.effectiveness(elem, tgt_types)
        if eff_mult > 1.0:
            eff.dmg_mult_percents.append(25.0)
            eff.tags.append("狂欢易伤+25%")
    elif dt == 200074:  # 偏振：受到自己携带技能系别的攻击伤害-40%
        if tgt.skills:
            tgt_elems = {db.get_skill(sid).element for sid in tgt.skills if db.get_skill(sid)}
            if elem in tgt_elems:
                eff.dmg_mult_percents.append(-40.0)
                eff.tags.append("偏振-40%")
        else:
            eff.uncertain_for_narrow = True
    elif dt == 200232 and sk.cost <= 1:  # 逐魂鸟：免疫能耗<=1的攻击技能
        eff.def_indep_mult = 0.0
        eff.tags.append("逐魂鸟免疫")
    elif dt == 200266 and sk.cost <= 2:  # 麦香驼：免疫能耗<=2的技能伤害
        eff.def_indep_mult = 0.0
        eff.tags.append("麦香驼免疫")
    elif dt == 200157 and att.energy == 0:  # 惊吓：能量为0的精灵无法造成伤害
        eff.def_indep_mult = 0.0
        eff.tags.append("惊吓免疫")
    elif dt == 298054:  # 金月陨星：防御增加20%
        eff.def_mod_delta += 20.0
        eff.tags.append("金月陨星防+20%")
    elif dt == 200327 and (tgt.level or 60) < 80 and 23000080 not in tgt.buffs:  # 恶龙的奢望（防与 Buff 23000080 重复计算）
        eff.dmg_mult_percents.append(40.0)
        eff.tags.append("奢望易伤+40%")
    elif dt in (200328, 280041) and (tgt.level or 60) < 80 and not any(b in tgt.buffs for b in (23000070, 23000071)):  # 圣龙的心愿/守护
        eff.dmg_mult_percents.append(30.0)
        eff.tags.append("圣龙易伤+30%")

    return eff
