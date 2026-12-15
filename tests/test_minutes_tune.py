"""The minutes blend tuner: its scoring, known optima, guards and report.

Synthetic season, club 1 at home to club 2 in GW1-8. Midfielder 11 (code 1011) started every
match last season for 90 minutes; midfielder 12 has no last season and starts every match for
90. Player 11 this season, by case:
  - "returns": unused in GW1, then starts every match for 90. Last season is closer to what
    follows than his thin start, so the largest k is best.
  - "dropped": unused in every gameweek. This season's rates are exactly right, so k = 0 is best
    (every error is 0 there).
The reads are as of 1 and 2 with a five-gameweek horizon, scored from a read as of 7; only 11
has a last season, so each read scores his 5 fixtures.
The real run (2025/26 as-of 1-37) is too slow for the suite; its curve is in docs/decisions.md.
"""

from __future__ import annotations

import logging

import pandas as pd
import pytest

from fpl.ingest import ROOT, load_config
from fpl.models import minutes_tune
from fpl.models.elo import model_config, pipeline_config
from fpl.models.last_season import LastSeason
from fpl.models.minutes import MinutesSettings
from fpl.models.minutes_tune import curve, tune
from minutes_tables import PREM, tables

SEASON = "2025-2026"
GRID = [0.0, 3.0, 30.0]
SCORING = load_config(ROOT / "config" / "scoring.yaml")
LAST = LastSeason(pd.DataFrame({"start_rate": [1.0], "p60_given_start": [1.0],
                                "minutes_given_start": [90.0], "bench_rate": [0.0],
                                "minutes_given_bench": [0.0]},
                               index=pd.Index([1011], name="player_code")), pd.DataFrame())
WEEKS = {"returns": [(0, 0)] + [(90, 1)] * 7, "dropped": [(0, 0)] * 8}


def season_tables(case: str, as_of: int) -> dict[str, pd.DataFrame]:
    """The synthetic season as a backtest read as of `as_of`."""
    history = [(11, 1, g, m, s) for g, (m, s) in enumerate(WEEKS[case], start=1) if g <= as_of]
    history += [(12, 1, g, 90, 1) for g in range(1, as_of + 1)]
    t = tables(history, [(g, 1, 2) for g in range(1, 9)],
               [(11, 1, "MID", "a", None), (12, 1, "MID", "a", None)])
    t["dim_player"] = t["dim_player"].assign(player_code=t["dim_player"].player_id + 1000)
    t["fact_fixture"] = t["fact_fixture"].assign(stats_complete=t["fact_fixture"].gw <= as_of)
    # tables() names GW g's match m{g - 1}.
    t["fact_player_match"] = pd.DataFrame(
        [(p, c, f"m{g - 1}", m) for p, c, g, m, _ in history if m > 0],
        columns=["player_id", "team_id", "match_id", "minutes"])
    t["fact_player_spell"] = pd.DataFrame(
        [(p, f"m{g - 1}", 0.0) for p, _, g, _, s in history if s > 0],
        columns=["player_id", "match_id", "spell_start"])
    return t


def small_config() -> dict:
    cfg = model_config()
    cfg["minutes_tune"] |= {"as_of_gameweeks": [1, 2], "early_as_of_gameweeks": [1, 1],
                            "blend_matches_grid": GRID}
    return cfg


def fake_loads(monkeypatch: pytest.MonkeyPatch, case: str,
               last: LastSeason | None = LAST) -> list[tuple]:
    """Answer the tuner's reads from the synthetic season; return the calls."""
    calls: list[tuple] = []

    def load(season: str, as_of: int, mode: str) -> dict[str, pd.DataFrame]:
        calls.append((season, as_of, mode))
        return season_tables(case, as_of)

    def load_last(*args: object) -> LastSeason | None:
        calls.append(args)
        return last

    monkeypatch.setattr(minutes_tune, "load_as_of", load)
    monkeypatch.setattr(minutes_tune, "load_last_season", load_last)
    return calls


@pytest.mark.parametrize(("case", "best"), [("returns", 30.0), ("dropped", 0.0)])
def test_the_known_best_k_has_the_lowest_p60_brier(monkeypatch: pytest.MonkeyPatch, case: str,
                                                   best: float) -> None:
    fake_loads(monkeypatch, case)
    c = curve(tune(SEASON, [1, 2], 7, small_config(), SCORING, PREM)).set_index("blend_matches")
    assert list(c.index) == GRID and (c.rows == 10).all()
    assert c.p60_brier.idxmin() == best
    ordered = c.p60_brier if best == 0 else c.p60_brier[::-1]
    assert ordered.is_monotonic_increasing


def test_with_the_right_rates_every_error_is_0(monkeypatch: pytest.MonkeyPatch) -> None:
    # "dropped" at k = 0: p_start and p_60 are 0, his bench rate the league's 0, so 0 minutes,
    # and he plays no minute (no fact_player_match row counts as 0).
    fake_loads(monkeypatch, "dropped")
    c = curve(tune(SEASON, [1, 2], 7, small_config(), SCORING, PREM)).set_index("blend_matches")
    assert c.loc[0.0, ["p60_brier", "start_brier", "minutes_rmse"]].tolist() == [0.0, 0.0, 0.0]
    # At k = 3, as of 1 (n = 1) his start rate is 3/4, as of 2 (n = 2) 3/5, each with
    # P(60 | start) 1 and 90 minutes a start.
    assert c.loc[3.0, "p60_brier"] == pytest.approx((5 * 0.75 ** 2 + 5 * 0.6 ** 2) / 10)
    assert c.loc[3.0, "minutes_rmse"] == pytest.approx(
        ((5 * 67.5 ** 2 + 5 * 54 ** 2) / 10) ** 0.5)


@pytest.mark.parametrize(("change", "match"), [
    ({"season": "2026-2027"}, "never tune on the holdout"),
    ({"season": "2099-2100"}, "must be in"),
    ({"as_of_gameweeks": [0, 37]}, "as_of_gameweeks"),
    ({"as_of_gameweeks": [1, 38]}, "as_of_gameweeks"),  # GW38 has no next gameweek
    ({"as_of_gameweeks": [10, 6]}, "as_of_gameweeks"),
    ({"early_as_of_gameweeks": [0, 5]}, "early_as_of_gameweeks"),
    ({"early_as_of_gameweeks": [30, 38]}, "early_as_of_gameweeks"),
    ({"early_as_of_gameweeks": [5, 1]}, "early_as_of_gameweeks"),
    ({"blend_matches_grid": [0, 6, 0]}, r"duplicate values \[0\.0\]"),
    ({"blend_matches_grid": [-1, 6]}, ">= 0"),
])
def test_main_refuses_a_bad_plan_before_reading(monkeypatch: pytest.MonkeyPatch, change: dict,
                                                match: str) -> None:
    cfg = model_config()
    cfg["minutes_tune"] |= change
    monkeypatch.setattr(minutes_tune, "model_config", lambda: cfg)
    monkeypatch.setattr(minutes_tune, "load_as_of", lambda *a: pytest.fail("must not load"))
    monkeypatch.setattr(minutes_tune, "load_last_season", lambda *a: pytest.fail("must not load"))
    with pytest.raises(ValueError, match=match):
        minutes_tune.main()


def test_main_refuses_the_current_season_even_if_not_the_newest(
        monkeypatch: pytest.MonkeyPatch) -> None:
    def three_seasons() -> dict:
        cfg = pipeline_config()
        return cfg | {"seasons": [*cfg["seasons"], {"id": "2027-2028", "gameweeks": 38}]}

    cfg = model_config()
    cfg["minutes_tune"]["season"] = "2026-2027"  # current, no longer the newest
    monkeypatch.setattr(minutes_tune, "pipeline_config", three_seasons)
    monkeypatch.setattr(minutes_tune, "model_config", lambda: cfg)
    monkeypatch.setattr(minutes_tune, "load_as_of", lambda *a: pytest.fail("must not load"))
    with pytest.raises(ValueError, match="never tune on the holdout"):
        minutes_tune.main()


def test_a_season_with_no_last_season_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_loads(monkeypatch, "returns", last=None)
    with pytest.raises(ValueError, match="no last season"):
        tune(SEASON, [1, 2], 7, small_config(), SCORING, PREM)


@pytest.mark.parametrize(("case", "have", "best", "verdict"), [
    ("returns", 0, "30", "DIFFERS"), ("dropped", 0, "0", "matches"),
    ("returns", 30, "30", "matches")])
def test_main_logs_both_curves_and_the_config_check(
        monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, case: str,
        have: int, best: str, verdict: str) -> None:
    calls = fake_loads(monkeypatch, case)
    cfg = small_config()
    cfg["minutes"]["blend_matches"] = have
    monkeypatch.setattr(minutes_tune, "model_config", lambda: cfg)
    with caplog.at_level(logging.INFO, logger="fpl.models.minutes_tune"):
        minutes_tune.main()
    assert f"Minimum: blend_matches {best} " in caplog.text and f"({verdict})" in caplog.text
    assert f"as of GW1-1 alone: blend_matches {best} " in caplog.text
    assert f"has blend_matches {have} " in caplog.text
    s = MinutesSettings.from_config(cfg, SCORING)
    assert calls == [(SEASON, s.long_minutes, s.prior_strength, cfg["attack"]["penalty_xg"]),
                     (SEASON, 7, "backtest"), (SEASON, 1, "backtest"), (SEASON, 2, "backtest")]
