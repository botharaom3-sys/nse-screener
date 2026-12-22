import datetime

import swing as sw

F = {"swing": {"min_trades_to_pass": 100, "min_t_to_pass": 2.0}}


def trade(d, r):
    return {"signal_date": d, "R_net": r, "days": 3, "reason": "target" if r > 0 else "stop"}


def make(per_year_R, n_per_year=40):
    out = []
    for y, r in per_year_R.items():
        for k in range(n_per_year):
            out.append(trade("%d-%02d-%02d" % (y, 1 + k % 12, 1 + k % 27), r + (0.05 if k % 2 else -0.05)))
    return out


def test_by_year_groups_and_averages_each_calendar_year():
    st = sw.stats(make({2022: 0.3, 2023: -0.2, 2024: 0.1}))
    assert [y["year"] for y in st["by_year"]] == ["2022", "2023", "2024"]
    assert [y["n"] for y in st["by_year"]] == [40, 40, 40]
    assert [round(y["exp_R"], 2) for y in st["by_year"]] == [0.30, -0.20, 0.10]


def test_a_result_carried_by_one_year_is_not_stable():
    st = {"by_year": [{"year": "2021", "n": 40, "exp_R": 1.5}, {"year": "2022", "n": 40, "exp_R": -0.2}, {"year": "2023", "n": 40, "exp_R": -0.1},
                      {"year": "2024", "n": 40, "exp_R": -0.3}, {"year": "2025", "n": 40, "exp_R": 0.1}]}
    assert not sw.stable_across_years(st)                              # 2 of 5 years positive = 40%


def test_three_of_five_positive_years_is_stable_and_thin_years_are_ignored():
    st = {"by_year": [{"year": "2021", "n": 40, "exp_R": 0.2}, {"year": "2022", "n": 40, "exp_R": 0.1}, {"year": "2023", "n": 40, "exp_R": -0.1},
                      {"year": "2024", "n": 40, "exp_R": 0.3}, {"year": "2025", "n": 40, "exp_R": -0.2}, {"year": "2026", "n": 3, "exp_R": -5.0}]}
    assert sw.stable_across_years(st)                                  # 3 of 5 judgeable years (the 3-trade year is ignored)


def test_fewer_than_three_judgeable_years_cannot_pass_the_test():
    # Changed deliberately: with fewer than 3 judgeable years stability cannot be shown, so it fails closed instead of passing by default.
    assert not sw.stable_across_years({"by_year": [{"year": "2025", "n": 50, "exp_R": -1.0}]})
    assert not sw.stable_across_years({})


def test_verdict_refuses_a_pass_when_the_years_are_unstable():
    base = {"n": 400, "exp_R": 0.2, "exp_first_half": 0.2, "exp_second_half": 0.2, "edge_R": 0.2, "edge_t": 3.0}
    stable = dict(base, by_year=[{"year": str(y), "n": 80, "exp_R": 0.2} for y in range(2021, 2026)])
    lucky = dict(base, by_year=[{"year": "2021", "n": 80, "exp_R": 1.4}] + [{"year": str(y), "n": 80, "exp_R": -0.05} for y in range(2022, 2026)])
    assert sw.verdict(stable, F) == "PASSED"
    assert sw.verdict(lucky, F) == "NOT PASSED"
