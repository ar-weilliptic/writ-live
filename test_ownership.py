"""Cost examples below are test inputs, not observed costs or vendor prices."""

from copy import deepcopy

import pytest

from ownership import compare_costs


@pytest.fixture
def demo():
    return {
        "years": 3, "rate": 150, "fee": 3000,
        "custom": {"setup": 80, "monthly": 6, "other": 0},
        "self": {"setup": 30, "monthly": 5, "other": 0},
        "paid": {"setup": 30, "monthly": 2, "other": 0},
    }


def test_lowest_unpaid_alternative_sets_the_ceiling(demo):
    original = deepcopy(demo)
    assert compare_costs(demo) == {
        "years": 3,
        "totals": {"custom": 44_400, "self": 31_500, "paid": 24_300},
        "baseline": "self", "best_alternative": 31_500,
        "fee_ceiling": 5400.0, "net_savings": 7200,
        "decision": "buy", "annual_fee": 3000,
    }
    assert demo == original


def test_existing_integration_has_no_remaining_setup_or_maintenance(demo):
    demo["custom"] = dict(setup=0, monthly=0, other=0)
    demo["fee"] = 0
    result = compare_costs(demo)
    assert result["baseline"] == "custom"
    assert result["decision"] == "build"
    assert result["fee_ceiling"] == 0.0
    assert result["net_savings"] == -15_300


def test_tie_and_higher_fee(demo):
    demo["fee"] = 5400
    assert compare_costs(demo)["decision"] == "tie"
    demo["fee"] += 1
    result = compare_costs(demo)
    assert result["net_savings"] == -3
    assert result["decision"] == "build"


def test_setup_once_and_other_costs_annual_with_fractional_ceiling(demo):
    demo.update(years=3, rate=1, fee=1)
    demo["custom"] = dict(setup=2, monthly=0, other=5)
    demo["paid"] = dict(setup=0, monthly=0, other=4)
    result = compare_costs(demo)
    assert result["fee_ceiling"] == 1.66
    assert result["net_savings"] == 2
    assert result["totals"] == {"custom": 17, "self": 210, "paid": 15}


@pytest.mark.parametrize("years", [1, 10])
def test_free_equivalent_options_choose_a_stable_baseline(demo, years):
    demo.update(rate=0, fee=0, years=years)
    result = compare_costs(demo)
    assert result["decision"] == "tie"
    assert result["baseline"] == "custom"
    assert result["net_savings"] == result["fee_ceiling"] == 0


@pytest.mark.parametrize("field,value", [
    ("years", 0), ("years", 11), ("years", True), ("rate", "150"), ("rate", -1),
    ("rate", 100_001), ("fee", 12.50), ("fee", 1_000_000_001), ("fee", None),
    ("paid", []), ("self", {"setup": 1}), ("custom", None), ("discount", 0),
])
def test_reject_invalid_payloads(demo, field, value):
    demo[field] = value
    with pytest.raises(ValueError):
        compare_costs(demo)


@pytest.mark.parametrize("field,value", [
    ("setup", -1), ("monthly", True), ("monthly", 1_000_001), ("other", 1.0),
    ("other", 1_000_000_001), ("unknown", 1),
])
def test_reject_invalid_cost_breakdown(demo, field, value):
    demo["paid"][field] = value
    with pytest.raises(ValueError):
        compare_costs(demo)


def test_missing_top_level_field(demo):
    del demo["rate"]
    with pytest.raises(ValueError):
        compare_costs(demo)
