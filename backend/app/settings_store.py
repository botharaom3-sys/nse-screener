"""User-editable settings: defaults, validation, and conversion to the engine's config dict."""
import copy
import json
from typing import Any, Dict

# (type, min, max). Strings use (str, None, None); bools (bool, None, None).
SCHEMA = {
    "risk": {
        "capital": (float, 1000, 1e9), "max_loss_per_trade": (float, 1, 1e8), "max_daily_loss": (float, 1, 1e8),
        "risk_pct": (float, 0.05, 10), "min_rr": (float, 1.0, 10), "max_recommendations": (int, 1, 50),
        "max_position_pct": (float, 1, 100), "max_trades_per_day": (int, 1, 50), "slippage_pct": (float, 0, 1),
    },
    "filters": {"min_price": (float, 1, 1e6), "max_price": (float, 5, 1e6), "min_value": (float, 0, 1e11)},
    "intraday": {
        "or_minutes": (int, 5, 120), "atr_mult": (float, 0.5, 5), "t1_r": (float, 0.5, 10), "t2_r": (float, 1, 20),
        "min_confirmations": (int, 3, 6), "min_rel_volume": (float, 0.5, 10), "min_room_r": (float, 0, 10),
        "max_signal_age_bars": (int, 1, 12), "max_stop_pct": (float, 0.2, 10), "allow_short": (bool, None, None),
        "max_day_move_pct": (float, 1, 25), "max_vwap_ext_pct": (float, 0.5, 20),
        "gap_min_pct": (float, 0.5, 15), "gap_max_pct": (float, 1, 25), "gap_min_rvol": (float, 1, 50), "gap_t1_r": (float, 0.5, 10), "gap_t2_r": (float, 1, 20), "early_until": (str, None, None),
        "shortlist": (int, 20, 400), "refresh_minutes": (int, 5, 60), "no_entries_after": (str, None, None), "flat_by": (str, None, None), "market_alignment": (bool, None, None),
    },
    "swing": {
        "rs_min": (float, 0, 99), "regime_filter": (bool, None, None), "only_passed": (bool, None, None),
        "min_traded_value": (float, 0, 1e11), "max_open_positions": (int, 1, 50), "max_position_pct": (float, 1, 100),
        "cost_roundtrip_pct": (float, 0, 5), "slippage_pct_per_side": (float, 0, 2), "max_charge_share": (float, 0.01, 1),
        "backtest_top": (int, 20, 500), "require_regime_up": (bool, None, None), "max_extension_atr": (float, 1, 8), "max_atr_pct": (float, 0.5, 10),
        "min_grade": (str, None, None), "max_correlation": (float, 0.3, 1.0), "gap_stress_mult": (float, 1, 5),
    },
    "runners": {
        "min_move_pct": (float, 3, 25), "max_move_pct": (float, 5, 25), "min_turnover_cr": (float, 0, 100000), "min_rvol": (float, 0, 50),
        "max_giveback_frac": (float, 0.1, 1.0), "pullback_min_pct": (float, 0.2, 10), "max_stop_pct": (float, 0.5, 15), "max_names": (int, 5, 60),
    },
    "schedule": {
        "enabled": (bool, None, None), "premarket": (str, None, None), "postclose": (str, None, None), "intraday_updates": (bool, None, None), "auto_run_on_open": (bool, None, None),
    },
}

DEFAULTS: Dict[str, Dict[str, Any]] = {
    # values come from the notebook's config.json where they existed (Rs 15,000 account, Rs 150 per trade, Rs 300 per day)
    "risk": {"capital": 15000.0, "max_loss_per_trade": 150.0, "max_daily_loss": 300.0, "risk_pct": 1.0, "min_rr": 1.5,
             "max_recommendations": 10, "max_position_pct": 100.0, "max_trades_per_day": 2, "slippage_pct": 0.03},
    "filters": {"min_price": 20.0, "max_price": 3000.0, "min_value": 2500000.0},
    "intraday": {"or_minutes": 15, "atr_mult": 1.5, "t1_r": 1.5, "t2_r": 2.5, "min_confirmations": 5, "min_rel_volume": 1.2,
                 "min_room_r": 1.0, "max_signal_age_bars": 3, "max_stop_pct": 3.0, "allow_short": True, "max_day_move_pct": 6.0, "max_vwap_ext_pct": 3.5, "gap_min_pct": 1.5, "gap_max_pct": 6.0, "gap_min_rvol": 3.0, "gap_t1_r": 2.0, "gap_t2_r": 3.0, "early_until": "11:00", "shortlist": 100,
                 "refresh_minutes": 15, "no_entries_after": "15:00", "flat_by": "15:10", "market_alignment": True},
    "swing": {"rs_min": 70.0, "regime_filter": True, "only_passed": False, "min_traded_value": 20000000.0, "max_open_positions": 3,
              "max_position_pct": 40.0, "cost_roundtrip_pct": 0.25, "slippage_pct_per_side": 0.10, "max_charge_share": 0.30,
              "backtest_top": 150, "require_regime_up": True, "max_extension_atr": 3.0, "max_atr_pct": 4.5, "min_grade": "B", "max_correlation": 0.75,
              "gap_stress_mult": 1.5},
    "runners": {"min_move_pct": 10.0, "max_move_pct": 20.6, "min_turnover_cr": 5.0, "min_rvol": 2.0, "max_giveback_frac": 0.5, "pullback_min_pct": 1.5,
                "max_stop_pct": 6.0, "max_names": 25},
    "schedule": {"enabled": True, "premarket": "08:30", "postclose": "15:50", "intraday_updates": True, "auto_run_on_open": True},
}


class SettingsError(ValueError):
    pass


def _coerce(group, key, value):
    typ, lo, hi = SCHEMA[group][key]
    if typ is bool:
        if isinstance(value, bool):
            return value
        raise SettingsError("%s.%s must be true or false" % (group, key))
    if typ is str:
        s = str(value).strip()
        if key == "min_grade":
            if s.upper() not in ("A", "B", "C"):
                raise SettingsError("swing.min_grade must be A, B or C")
            return s.upper()
        if key in ("no_entries_after", "flat_by", "premarket", "postclose", "early_until"):
            try:
                h, m = s.split(":")
                assert 0 <= int(h) < 24 and 0 <= int(m) < 60
            except Exception:
                raise SettingsError("%s.%s must look like 15:10" % (group, key))
            if key == "flat_by" and int(m) % 5:
                raise SettingsError("flat_by must be on a 5-minute mark, like 15:10")
        return s
    try:
        v = typ(value)
    except (TypeError, ValueError):
        raise SettingsError("%s.%s must be a number" % (group, key))
    if isinstance(value, bool) or (typ is float and (v != v)):
        raise SettingsError("%s.%s must be a number" % (group, key))
    if v < lo or v > hi:
        raise SettingsError("%s.%s must be between %s and %s" % (group, key, lo, hi))
    if key == "or_minutes" and v % 5:
        raise SettingsError("intraday.or_minutes must be a multiple of 5")
    return v


def merge(current: Dict, patch: Dict) -> Dict:
    """Validate `patch` (nested dict) and return current with it applied. Unknown keys are rejected, not ignored."""
    out = copy.deepcopy(current)
    for group, vals in (patch or {}).items():
        if group not in SCHEMA or not isinstance(vals, dict):
            raise SettingsError("unknown settings group: %s" % group)
        for key, value in vals.items():
            if key not in SCHEMA[group]:
                raise SettingsError("unknown setting: %s.%s" % (group, key))
            out[group][key] = _coerce(group, key, value)
    r, flt = out["risk"], out["filters"]
    if flt["max_price"] <= flt["min_price"]:
        raise SettingsError("filters.max_price must be above filters.min_price")
    if r["max_loss_per_trade"] > r["capital"] * 0.05:
        pass          # allowed, but the UI warns: above 5% of capital per trade is aggressive
    if r["max_daily_loss"] < r["max_loss_per_trade"]:
        raise SettingsError("risk.max_daily_loss must be at least risk.max_loss_per_trade")
    if out["intraday"]["t2_r"] <= out["intraday"]["t1_r"]:
        raise SettingsError("intraday.t2_r must be above intraday.t1_r")
    return out


def with_defaults(stored: Dict) -> Dict:
    out = copy.deepcopy(DEFAULTS)
    for g, vals in (stored or {}).items():
        if g in out and isinstance(vals, dict):
            for k, v in vals.items():
                if k in out[g]:
                    out[g][k] = v
    return out


def effective_max_loss(s: Dict) -> float:
    """The most any single trade may lose: the smaller of the fixed rupee cap and risk_pct of capital."""
    r = s["risk"]
    return round(min(r["max_loss_per_trade"], r["capital"] * r["risk_pct"] / 100.0), 2)


def engine_config(s: Dict, scanner_module) -> Dict:
    """Settings -> the dict the original engine expects (same keys as the notebook's config.json)."""
    f = json.loads(json.dumps(scanner_module.DEFAULTS))
    r, flt, sw, it = s["risk"], s["filters"], s["swing"], s["intraday"]
    f.update({"capital": r["capital"], "max_loss_per_trade": effective_max_loss(s), "max_daily_loss": r["max_daily_loss"],
              "max_position_pct": r["max_position_pct"], "max_trades_per_day": r["max_trades_per_day"],
              "min_price": flt["min_price"], "max_price": flt["max_price"], "min_value": flt["min_value"],
              "no_entries_after": it["no_entries_after"], "flat_by": it["flat_by"], "data_source": "upstox"})
    f["swing"].update({"rs_min": sw["rs_min"], "regime_filter": sw["regime_filter"], "min_traded_value": sw["min_traded_value"],
                       "max_open_positions": sw["max_open_positions"], "max_position_pct": sw["max_position_pct"],
                       "cost_roundtrip_pct": sw["cost_roundtrip_pct"], "slippage_pct_per_side": sw["slippage_pct_per_side"],
                       "max_charge_share": sw["max_charge_share"], "backtest_top": sw["backtest_top"]})
    return f


def intraday_cfg(s: Dict) -> Dict:
    from .intraday_plus import DEFAULT_CFG
    c = dict(DEFAULT_CFG)
    c.update({k: v for k, v in s["intraday"].items() if k in c})
    c["min_rr"] = s["risk"]["min_rr"]
    return c
