"""The attack prior-strength tuner: its errors, relative combination, guards and known optima.

Synthetic season: club 1's two forwards, 11 and 12, play 90 minutes in each of GW1-3 (m1-m3,
at home to club 2), and the club has 1.0 npxG and 0.5 xA a match. Each player's xA is half his
npxG. A fixture's per-gameweek npxG split sets the known optimum:
  - "persistent": 0.8/0.2, 0.8/0.2, 0.9/0.1. The raw share is closer to what follows than the
    club-position prior (0.5), so k = 0 is best.
  - "regresses": 1.0/0.0, 0.5/0.5, 0.5/0.5. GW1 is noise, so the largest k is best.
Last season (codes 111 and 112) for the early-season blend's discount d, with "persistent":
  - "same": 11 had 24 of 30 npxG on the pitch and 12 had 6, the roles that persist, so the
    largest d is best.
  - "swapped": 11 had 6 and 12 had 24, so last season misleads and d = 0 is best.
Every other test uses a last season holding neither player, so d changes nothing.
The real run (2025/26 as-of 1-37) is too slow for the suite; its curves are in
docs/decisions.md.
"""

from __future__ import annotations

import logging

import numpy as np
import pandas as pd
import pytest

from fpl.models import attack_tune
from fpl.models.attack import AttackSettings, player_match_history, shares_from_tables
from fpl.models.attack_tune import (
    read_errors,
    relative_curve,
    squared_errors,
    tune,
    tuning_plan,
    window_totals,
)
from fpl.models.elo import model_config, pipeline_config
from fpl.models.last_season import ATTACK_SUMS, LastSeason
from shot_tables import frame
from test_attack_shares import PEN, PREM, fixture, pmatch, shot, spell

SEASON = "2025-2026"
GRID = [0, 90, 900, 5400]
SPLITS = {"persistent": [(0.8, 0.2), (0.8, 0.2), (0.9, 0.1)],
          "regresses": [(1.0, 0.0), (0.5, 0.5), (0.5, 0.5)]}


def season_tables(splits: list[tuple[float, float]], as_of: int) -> dict[str, pd.DataFrame]:
    """The synthetic season as a backtest read as of `as_of`: later matches schedule only."""
    pm, sp, sh, fx = [], [], [], []
    for gw, (a, b) in enumerate(splits, start=1):
        mid, done = f"m{gw}", gw <= as_of
        fx.append(fixture(mid, gw, 1, 2, complete=done))
        if done:
            pm += [pmatch(mid, 11, 1, 90, xg=a, xa=a / 2), pmatch(mid, 12, 1, 90, xg=b, xa=b / 2)]
            sp += [spell(mid, 11, 1, 0.0, np.nan), spell(mid, 12, 1, 0.0, np.nan)]
            sh += [shot(mid, 2 * gw, 1, 11, 10.0, a), shot(mid, 2 * gw + 1, 1, 12, 20.0, b)]
    players = [{"player_id": p, "team_id": 1, "position": "FWD", "player_code": p + 100}
               for p in (11, 12)]
    return {"dim_player": frame("dim_player", players),
            "fact_fixture": frame("fact_fixture", fx),
            "fact_player_match": frame("fact_player_match", pm),
            "fact_shot": frame("fact_shot", sh),
            "fact_player_spell": frame("fact_player_spell", sp)}


DISCOUNTS = [0.0, 0.5, 1.0]
NO_LAST = LastSeason(pd.DataFrame(), pd.DataFrame(columns=ATTACK_SUMS, dtype="float64"))


def last_season(roles: str) -> LastSeason:
    """Last season for 11 and 12 (module docstring), xA half of npxG."""
    own = {"same": [24.0, 6.0], "swapped": [6.0, 24.0]}[roles]
    attack = pd.DataFrame({"minutes": 2700, "npxg": own, "team_npxg_on": 30.0,
                           "xa": [x / 2 for x in own], "team_xa_on": 15.0},
                          index=pd.Index([111, 112], name="player_code"))
    return LastSeason(pd.DataFrame(), attack)


def small_config(grid: list[float] | None = None) -> dict:
    """The real config on the synthetic grids, with k = 900 and d = 0 whatever
    config/model.yaml holds."""
    cfg = model_config()
    cfg["attack"] |= {"prior_minutes": 900, "last_season_discount": 0}
    cfg["attack_tune"] |= {"as_of_gameweeks": [1, 2], "early_as_of_gameweeks": [1, 1],
                           "prior_minutes_grid": grid or GRID,
                           "last_season_discount_grid": DISCOUNTS}
    return cfg


def fake_loads(monkeypatch: pytest.MonkeyPatch, case: str,
               last: LastSeason | None = NO_LAST) -> list[tuple]:
    """Answer the tuner's `load_as_of` and last-season calls from the synthetic season;
    return the calls."""
    calls: list[tuple] = []

    def fake(season: str, as_of: int, mode: str) -> dict[str, pd.DataFrame]:
        calls.append((season, as_of, mode))
        return season_tables(SPLITS[case], as_of)

    def fake_last(season: str, cfg: dict) -> LastSeason | None:
        calls.append((season, "last season"))
        return last

    monkeypatch.setattr(attack_tune, "load_as_of", fake)
    monkeypatch.setattr(attack_tune, "last_season_for", fake_last)
    return calls


def run(monkeypatch: pytest.MonkeyPatch, case: str) -> tuple[pd.DataFrame, list]:
    calls = fake_loads(monkeypatch, case)
    errors, left_out = tune(SEASON, [1, 2], 7, small_config(), PREM)
    assert left_out == 0
    return relative_curve(errors[errors.last_season_discount == 0]).set_index(
        "prior_minutes"), calls


def test_persistent_shares_pick_k_zero_with_hand_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    curve, calls = run(monkeypatch, "persistent")
    assert curve.total_rel.idxmin() == 0
    # k = 0, npxG: as-of 1 predicts 0.8 x 2.0 vs 1.7 and 0.2 x 2.0 vs 0.3; as-of 2, 0.8 vs 0.9
    # and 0.2 vs 0.1: four errors of 0.01. xA: the same at half scale, four of 0.0025.
    assert curve.loc[0, ["npxg_sse", "xa_sse"]].tolist() == pytest.approx([0.04, 0.01])
    assert curve.loc[0, ["npxg_rel", "xa_rel", "total_rel"]].tolist() == pytest.approx([1, 1, 2])
    assert curve.npxg_sse.is_monotonic_increasing and curve.xa_sse.is_monotonic_increasing
    assert (curve.player_windows == 4).all()
    # Last season, realised values from one read as of the last window's end, then one read
    # per as-of.
    assert calls == [(SEASON, "last season"), (SEASON, 7, "backtest"), (SEASON, 1, "backtest"),
                     (SEASON, 2, "backtest")]


def test_regressing_shares_pick_the_largest_k(monkeypatch: pytest.MonkeyPatch) -> None:
    curve, _ = run(monkeypatch, "regresses")
    assert curve.total_rel.idxmin() == max(GRID)
    assert curve.npxg_sse.is_monotonic_decreasing and (curve.npxg_sse > 0).all()
    # k = 0, npxG: as-of 1, 1.0 x 2 vs 1 and 0 vs 1; as-of 2, 0.75 vs 0.5 and 0.25 vs 0.5.
    assert curve.loc[0, "npxg_sse"] == pytest.approx(2.125)


def test_the_tuners_shares_are_the_models() -> None:
    # read_errors calls player_match_history and shrunk_shares itself; check against
    # shares_from_tables at a grid k by hand from its shares.
    tables = season_tables(SPLITS["regresses"], 1)
    realised = player_match_history(season_tables(SPLITS["regresses"], 3), 3, PREM, PEN)
    totals = window_totals(realised, tables["fact_fixture"].set_index("match_id").gw, 2, 3)
    shares = shares_from_tables(tables, 1, AttackSettings(PEN, 900.0, 50.0, 0.0), PREM)
    expected = squared_errors(shares, totals)
    got = read_errors(tables, 1, totals, [900.0], AttackSettings(PEN, 0.0, 50.0, 0.0), PREM)
    assert got.loc[0, ["npxg_sse", "xa_sse", "player_windows"]].tolist() == pytest.approx(
        list(expected))


def test_window_totals_sum_only_the_windows_gameweeks() -> None:
    realised = player_match_history(season_tables(SPLITS["persistent"], 3), 3, PREM, PEN)
    gw = pd.Series({"m1": 1, "m2": 2, "m3": 3})
    out = window_totals(realised, gw, 2, 3).set_index("player_id")
    assert out.loc[11, ["npxg", "team_npxg_on", "xa", "team_xa_on"]].tolist() == pytest.approx(
        [1.7, 2.0, 0.85, 1.0])


def test_the_relative_combination_can_pick_neither_metrics_own_best() -> None:
    errors = pd.DataFrame({"prior_minutes": [0.0, 90.0, 900.0], "player_windows": [5, 5, 5],
                           "npxg_sse": [2.0, 1.0, 1.2], "xa_sse": [10.0, 20.0, 11.0]})
    curve = relative_curve(errors).set_index("prior_minutes")
    # npxG over its best 1.0: 2, 1, 1.2; xA over its best 10: 1, 2, 1.1. Sums 3, 3, 2.3.
    assert curve.total_rel.tolist() == pytest.approx([3.0, 3.0, 2.3])
    assert curve.total_rel.idxmin() == 900.0


def test_the_relative_curve_sums_reads_before_dividing() -> None:
    errors = pd.DataFrame({"prior_minutes": [0.0, 90.0] * 2, "player_windows": [2] * 4,
                           "npxg_sse": [1.0, 3.0, 3.0, 2.0], "xa_sse": [1.0, 1.0, 1.0, 1.0]})
    curve = relative_curve(errors).set_index("prior_minutes")
    assert curve.npxg_rel.tolist() == pytest.approx([1.0, 1.25])  # 4 and 5 over 4
    assert curve.player_windows.tolist() == [4, 4]


def test_a_zero_best_error_is_refused() -> None:
    errors = pd.DataFrame({"prior_minutes": [0.0], "player_windows": [1], "npxg_sse": [0.0],
                           "xa_sse": [1.0]})
    with pytest.raises(ValueError, match="npxg squared error is 0"):
        relative_curve(errors)


def test_a_player_with_no_team_npxg_on_the_pitch_scores_his_own_npxg_at_every_share() -> None:
    # On after the club's last shot: the prediction is 0 whatever his share, so his error is
    # his own npxG squared (here a data gap of 0.1) and k cannot move it.
    totals = pd.DataFrame({"player_id": [7], "npxg": [0.1], "team_npxg_on": [0.0],
                           "xa": [0.0], "team_xa_on": [0.0]})
    for share in (0.0, 0.3, 1.0):
        shares = pd.DataFrame({"player_id": [7], "npxg_share": [share], "xa_share": [share]})
        assert squared_errors(shares, totals) == pytest.approx((0.01, 0.0, 1))


def test_k_zero_with_a_debutant_gives_finite_errors() -> None:
    # 13 first plays in GW2: at as-of 1 with k = 0 he has no minutes, so his share is the
    # (unshrunk) club-position prior, never NaN.
    tables = season_tables(SPLITS["persistent"], 1)
    tables["dim_player"] = frame("dim_player", [
        {"player_id": p, "team_id": 1, "position": "FWD"} for p in (11, 12, 13)])
    totals = pd.DataFrame({"player_id": [11, 12, 13], "npxg": [1.7, 0.3, 0.2],
                           "team_npxg_on": [2.0, 2.0, 1.0], "xa": [0.0] * 3,
                           "team_xa_on": [0.0] * 3})
    out = read_errors(tables, 1, totals, [0.0], AttackSettings(PEN, 0.0, 50.0, 0.0), PREM)
    # 13 takes the club forward share 0.5: (0.5 x 1.0 - 0.2)^2 = 0.09, plus 0.01 + 0.01.
    assert out.loc[0, "npxg_sse"] == pytest.approx(0.11)
    assert np.isfinite(out[["npxg_sse", "xa_sse"]].to_numpy()).all()


def test_the_real_plan_is_2025_26_as_of_1_to_37_and_never_the_holdout() -> None:
    cfg, pcfg = model_config(), pipeline_config()
    season, gws, early, last = tuning_plan(cfg, pcfg)
    assert (season, gws, early, last) == ("2025-2026", list(range(1, 38)), [1, 2, 3, 4, 5], 38)
    assert cfg["attack_tune"]["last_season_discount_grid"] == [
        0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0]
    assert season not in ("2026-2027", pcfg["current_season"], pcfg["seasons"][-1]["id"])
    assert cfg["attack_tune"]["prior_minutes_grid"] == [0, 45, 90, 180, 270, 360, 450, 540, 720,
                                                        900, 1350, 1800, 2700, 5400]


@pytest.mark.parametrize(("change", "match"), [
    ({"season": "2026-2027"}, "never tune on the holdout"),
    ({"season": "2099-2100"}, "must be in"),
    ({"as_of_gameweeks": [0, 37]}, "as_of_gameweeks"),
    ({"as_of_gameweeks": [1, 38]}, "as_of_gameweeks"),  # GW38 has no next gameweek
    ({"as_of_gameweeks": [10, 6]}, "as_of_gameweeks"),
    ({"prior_minutes_grid": [0, 90, 0]}, r"duplicate values \[0\.0\]"),
    ({"prior_minutes_grid": [-45, 90]}, ">= 0"),
])
def test_main_refuses_a_bad_plan_before_reading(monkeypatch: pytest.MonkeyPatch, change: dict,
                                                match: str) -> None:
    cfg = model_config()
    cfg["attack_tune"] |= change
    monkeypatch.setattr(attack_tune, "model_config", lambda: cfg)
    monkeypatch.setattr(attack_tune, "load_as_of", lambda *a: pytest.fail("must not load"))
    with pytest.raises(ValueError, match=match):
        attack_tune.main()


def test_main_refuses_the_current_season_even_if_not_the_newest(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    def three_seasons() -> dict:
        cfg = pipeline_config()
        return cfg | {"seasons": [*cfg["seasons"], {"id": "2027-2028", "gameweeks": 38}]}

    cfg = model_config()
    cfg["attack_tune"]["season"] = "2026-2027"  # current, no longer the newest
    monkeypatch.setattr(attack_tune, "pipeline_config", three_seasons)
    monkeypatch.setattr(attack_tune, "model_config", lambda: cfg)
    monkeypatch.setattr(attack_tune, "load_as_of", lambda *a: pytest.fail("must not load"))
    with pytest.raises(ValueError, match="never tune on the holdout"):
        attack_tune.main()


@pytest.mark.parametrize(("case", "best", "verdict"), [
    ("persistent", "0", "DIFFERS"), ("regresses", "5400", "DIFFERS")])
def test_main_logs_the_curve_and_the_config_check(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, case: str, best: str,
    verdict: str
) -> None:
    calls = fake_loads(monkeypatch, case)
    monkeypatch.setattr(attack_tune, "model_config", lambda: small_config())
    with caplog.at_level(logging.INFO, logger="fpl.models.attack_tune"):
        attack_tune.main()
    assert f"Minimum: prior_minutes {best} " in caplog.text
    assert f"has prior_minutes 900 ({verdict})" in caplog.text
    assert "0 player-windows left out" in caplog.text
    assert {call[0] for call in calls} == {SEASON}


def test_main_says_matches_when_the_config_holds_the_minimum(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    fake_loads(monkeypatch, "persistent")
    cfg = small_config()
    cfg["attack"]["prior_minutes"] = 0
    monkeypatch.setattr(attack_tune, "model_config", lambda: cfg)
    with caplog.at_level(logging.INFO, logger="fpl.models.attack_tune"):
        attack_tune.main()
    assert "Minimum: prior_minutes 0 " in caplog.text
    assert "has prior_minutes 0 (matches)" in caplog.text


def test_a_window_player_missing_from_the_reads_dim_player_is_counted_as_left_out(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake(season: str, as_of: int, mode: str) -> dict[str, pd.DataFrame]:
        tables = season_tables(SPLITS["persistent"], as_of)
        if as_of < 7:  # 12 is not in the as-of reads' dim_player
            tables["dim_player"] = tables["dim_player"].query("player_id == 11")
        return tables

    monkeypatch.setattr(attack_tune, "load_as_of", fake)
    monkeypatch.setattr(attack_tune, "last_season_for", lambda *a: NO_LAST)
    errors, left_out = tune(SEASON, [1, 2], 7, small_config(), PREM)
    at_0 = relative_curve(errors[errors.last_season_discount == 0])
    assert left_out == 2 and (at_0.player_windows == 2).all()


@pytest.mark.parametrize(("roles", "best"), [("same", 1.0), ("swapped", 0.0)])
def test_the_discount_follows_whether_last_seasons_roles_still_hold(
        monkeypatch: pytest.MonkeyPatch, roles: str, best: float) -> None:
    fake_loads(monkeypatch, "persistent", last_season(roles))
    errors, _ = tune(SEASON, [1, 2], 7, small_config(), PREM)
    curve = relative_curve(errors[errors.prior_minutes == 900],
                           by="last_season_discount").set_index("last_season_discount")
    assert list(curve.index) == DISCOUNTS and curve.total_rel.idxmin() == best


def test_at_d_0_a_last_season_changes_no_error(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_loads(monkeypatch, "persistent", last_season("same"))
    with_last, _ = tune(SEASON, [1, 2], 7, small_config(), PREM)
    fake_loads(monkeypatch, "persistent")
    without, _ = tune(SEASON, [1, 2], 7, small_config(), PREM)
    at_0 = with_last[with_last.last_season_discount == 0].reset_index(drop=True)
    pd.testing.assert_frame_equal(at_0, without[without.last_season_discount == 0]
                                  .reset_index(drop=True), check_exact=True)


def test_a_season_with_no_last_season_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_loads(monkeypatch, "persistent", last=None)
    with pytest.raises(ValueError, match="no last season"):
        tune(SEASON, [1, 2], 7, small_config(), PREM)


@pytest.mark.parametrize(("change", "match"), [
    ({"last_season_discount_grid": [0, 0.5, 0]}, r"duplicate values \[0\.0\]"),
    ({"last_season_discount_grid": [0, 1.5]}, "within 0-1"),
    ({"last_season_discount_grid": [-0.1, 0.5]}, "within 0-1"),
    ({"early_as_of_gameweeks": [0, 5]}, "early_as_of_gameweeks"),
    ({"early_as_of_gameweeks": [5, 40]}, "early_as_of_gameweeks"),
    ({"prior_minutes_grid": [0, 90, 1800]}, "is not in attack_tune.prior_minutes_grid"),
])
def test_main_refuses_a_bad_blend_plan_before_reading(monkeypatch: pytest.MonkeyPatch,
                                                      change: dict, match: str) -> None:
    cfg = model_config()
    cfg["attack_tune"] |= change
    monkeypatch.setattr(attack_tune, "model_config", lambda: cfg)
    monkeypatch.setattr(attack_tune, "load_as_of", lambda *a: pytest.fail("must not load"))
    monkeypatch.setattr(attack_tune, "last_season_for", lambda *a: pytest.fail("must not load"))
    with pytest.raises(ValueError, match=match):
        attack_tune.main()


def test_main_logs_the_discount_then_k_at_it_then_the_joint_minimum(
        monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    fake_loads(monkeypatch, "persistent", last_season("same"))
    monkeypatch.setattr(attack_tune, "model_config", lambda: small_config())
    with caplog.at_level(logging.INFO, logger="fpl.models.attack_tune"):
        attack_tune.main()
    text = caplog.text
    assert "Minimum: last_season_discount 1 at prior_minutes 900 " in text
    assert "as of GW1-1 alone: last_season_discount 1 " in text
    assert "has last_season_discount 0 (DIFFERS)" in text
    assert "Minimum: prior_minutes " in text and " at last_season_discount 1 " in text
    assert "Joint minimum over the grid: last_season_discount " in text
    assert text.index("Minimum: last_season_discount") < text.index("Minimum: prior_minutes")
