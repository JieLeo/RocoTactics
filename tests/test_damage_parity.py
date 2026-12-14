"""伤害引擎自包含基准向量测试（覆盖 float32 截断、多段、本系、克制、独立乘区等边界）。"""
from core import damage as dmg

# (args_tuple, expected_total, expected_segments)
GOLDEN_CASES = [
    ((250, 180, 80, 1.0, False, {}), 100, [100]),
    ((250, 180, 80, 2.0, True, {}), 250, [250]),
    ((312, 212, 120, 0.5, True, {"attackerLevel": 60}), 99, [99]),
    ((312, 212, 120, 4.0, True, {"attackerLevel": 50}), 699, [699]),
    ((280, 195, 75, 1.0, False, {"attackModifierPercent": 20, "defenseModifierPercent": -20}), 139, [139]),
    ((280, 195, 75, 2.0, True, {"attackModifierPercent": -30, "defenseModifierPercent": 40}), 133, [133]),
    ((400, 150, 45, 1.0, True, {"hitCount": 3, "flatPowerBonus": 10}), 495, [165, 165, 165]),
    ((350, 240, 90, 2.0, False, {"effectivePowerPercent": 50, "damageMultiplierPercents": [25, -30]}), 310, [310]),
    ((220, 220, 60, 0.25, False, {"effectivePowerPercent": -20, "powerPercent": 30}), 14, [14]),
    ((500, 100, 150, 2.0, True, {"extraDamage": 25, "uses": 2}), 3434, [1692]),
    ((180, 310, 100, 1.0, True, {"attackerIndependentMultiplier": 1.5, "defenderIndependentMultiplier": 0.7}), 68, [68]),
    ((410, 260, 80, 1.0, False, {"hitCount": 4, "extraDamage": 12, "uses": 2, "attackerLevel": 75}), 1096, [134, 134, 134, 134]),
]


def test_damage_golden_vectors():
    for args, exp_total, exp_segs in GOLDEN_CASES:
        got = dmg.damage(*args)
        assert got["min"] == exp_total and got["max"] == exp_total, (args, got, exp_total)
        assert got["segmentDamages"] == exp_segs, (args, got, exp_segs)
