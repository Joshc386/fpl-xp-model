"""Attack shares on the real upstream checkout (skipped when it is not there).

Internal consistency only: keys, ranges, position order and the club totals the shares
rebuild. Nothing here compares a prediction with an outcome; 2026/27 is the holdout.
"""

from __future__ import annotations

from collections.abc import Iterator

import pandas as pd
import pytest

from fpl.features import load_as_of
from fpl.ingest import ROOT, load_config, upstream_data_dir
from fpl.models import attack, elo, minutes
from fpl.models.attack import (
    FIXTURE_COLUMNS,
    OUT_COLUMNS,
    assists_by_position,
    attack_shares,
    league_rates,
    player_match_history,
)
from fpl.models.elo import model_config
from fpl.models.last_season import LastSeason, load_last_season
from fpl.models.team_goals import team_goals

CFG = load_config(ROOT / "config" / "pipeline.yaml")
PENALTY_XG = float(model_config()["attack"]["penalty_xg"])
RULES_FROM = str(model_config()["attack"]["assist_rules_from"])
POOL_SEASONS = int(model_config()["goals_model"]["pool_seasons"])
PRIOR_XA = float(model_config()["attack"]["assists_prior_xa"])
POSITIONS = ["GKP", "DEF", "MID", "FWD"]
pytestmark = pytest.mark.skipif(
    not (upstream_data_dir(CFG) / "2026-2027" / "By Gameweek" / "GW10").exists(),
    reason="no upstream checkout",
)
READS = [("2025-2026", 38, "backtest"), ("2025-2026", 10, "backtest"),
         ("2026-2027", 10, "live")]


@pytest.fixture(scope="module")
def real() -> Iterator[dict]:
    """(tables, attack_shares) for each of `READS`, the loader memoised for the module."""
    cache: dict[tuple[str, int, str], dict] = {}

    def load(season: str, as_of: int, mode: str) -> dict:
        if (season, as_of, mode) not in cache:
            cache[(season, as_of, mode)] = load_as_of(season, as_of, mode)
        return cache[(season, as_of, mode)]

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(attack, "load_as_of", load)
        yield {r: (load(*r), attack_shares(*r)) for r in READS}


@pytest.mark.parametrize("read", READS)
def test_one_row_per_dim_player_player_with_bounded_shares(real: dict, read: tuple) -> None:
    tables, out = real[read]
    assert list(out.columns) == OUT_COLUMNS
    assert not out.player_id.duplicated().any()
    assert set(out.player_id) == set(tables["dim_player"].player_id)
    assert not out.isna().any().any()
    for col in ("npxg_share", "xa_share"):
        assert out[col].between(0, 1).all()


@pytest.mark.parametrize("read", READS)
def test_forwards_take_the_biggest_npxg_share_and_keepers_the_smallest(
        real: dict, read: tuple) -> None:
    _, out = real[read]
    mean = out[out.minutes >= 450].groupby("position").npxg_share.mean()
    assert mean["FWD"] > mean["MID"] > mean["DEF"] > mean["GKP"]


@pytest.mark.parametrize("read", READS)
def test_shares_times_team_on_the_pitch_rebuild_each_clubs_total(real: dict, read: tuple) -> None:
    # Within 15%: players who left the league are not in dim_player, and fact_player_match xG
    # differs from the shot table's (decided 2026-12-05; 2026/27 runs about 1.5% above it).
    tables, out = real[read]
    hist = player_match_history(tables, read[1], CFG["premier_league_tag"], PENALTY_XG)
    hist = hist.merge(out[["player_id", "npxg_share", "xa_share"]], on="player_id")
    total = hist.drop_duplicates(["match_id", "team_id"]).groupby("team_id")[
        ["team_npxg_match", "team_xa_match"]].sum()
    rebuilt = pd.DataFrame({
        "npxg": (hist.npxg_share * hist.team_npxg_on).groupby(hist.team_id).sum(),
        "xa": (hist.xa_share * hist.team_xa_on).groupby(hist.team_id).sum()})
    ratio = rebuilt.npxg / total.team_npxg_match, rebuilt.xa / total.team_xa_match
    for r in ratio:
        assert r.between(0.85, 1.15).all(), r.describe()


def test_2627_blank_shots_count_on_the_pitch(real: dict) -> None:
    tables, _ = real[("2026-2027", 10, "live")]
    shots = tables["fact_shot"]
    assert shots.player_id.isna().sum() > 100
    hist = player_match_history(tables, 10, CFG["premier_league_tag"], PENALTY_XG)
    open_play = shots[~shots.is_penalty & ~shots.is_own_goal]
    by_match = hist.drop_duplicates(["match_id", "team_id"]).team_npxg_match.sum()
    assert by_match == pytest.approx(open_play.xg.sum())


# --- the hand-off (task 7b) ---------------------------------------------------------------

HANDOFF_READS = [("2025-2026", 20, "backtest"), ("2026-2027", 10, "live")]


@pytest.fixture(scope="module")
def handoff() -> Iterator[dict]:
    """(player_minutes, team_goals, rates, assists ratio per minutes row, attack) for each
    of `HANDOFF_READS`."""
    cache: dict[tuple[str, int, str], dict] = {}

    def load(season: str, as_of: int, mode: str) -> dict:
        if (season, as_of, mode) not in cache:
            cache[(season, as_of, mode)] = load_as_of(season, as_of, mode)
        return cache[(season, as_of, mode)]

    with pytest.MonkeyPatch.context() as mp:
        for module in (elo, minutes, attack):
            mp.setattr(module, "load_as_of", load)
        out = {}
        for r in HANDOFF_READS:
            history = elo.load_history(*r)
            prem = CFG["premier_league_tag"]
            rates = league_rates(history, POOL_SEASONS, RULES_FROM, prem)
            by_pos = assists_by_position(history, RULES_FROM, prem, rates.assists_ratio,
                                         PRIOR_XA, POSITIONS)
            mins = minutes.player_minutes(*r)
            pos = history[-1].tables["dim_player"].set_index("player_id").position
            ratio = mins.player_id.map(pos).map(by_pos)
            out[r] = (mins, team_goals(*r), rates, ratio, attack.attack(*r))
        yield out


@pytest.mark.parametrize("read", HANDOFF_READS)
def test_handoff_has_the_player_minutes_rows_and_no_gaps(handoff: dict, read: tuple) -> None:
    mins, _, _, _, out = handoff[read]
    keys = ["player_id", "team_id", "match_id", "gw"]
    assert list(out.columns) == FIXTURE_COLUMNS
    pd.testing.assert_frame_equal(out[keys], mins[keys])
    assert not out.isna().any().any()
    assert (out[["xg", "xa", "xp_goals", "xp_assists"]] >= 0).all().all()


@pytest.mark.parametrize("read", HANDOFF_READS)
def test_handoff_club_fixtures_add_up_to_the_team_goals(handoff: dict, read: tuple) -> None:
    _, tg, rates, ratio, out = handoff[read]
    # Σ xa / his position's assists ratio over a club-fixture is the club's expected xA.
    out = out.assign(xa_raw=out.xa / ratio.to_numpy())
    sums = out.groupby(["team_id", "match_id"])[["xg", "xa_raw"]].sum()
    tg = tg.set_index(["team_id", "match_id"]).loc[sums.index]
    lam_np = (tg.lambda_for - tg.lambda_pen) * (1 - rates.own_goal_rate)
    pens = sums.xg - lam_np
    assert (pens > -1e-9).all() and (pens <= tg.lambda_pen + 1e-9).all()
    assert sums.xa_raw.to_numpy() == pytest.approx((lam_np * rates.xa_per_npxg).to_numpy())


def test_rates_at_the_end_of_2526() -> None:
    history = elo.load_history("2025-2026", 38, "backtest")
    rates = league_rates(history, POOL_SEASONS, RULES_FROM, CFG["premier_league_tag"])
    # 40 own goals in 1,045 goals; 942 FPL assists on 680.05 xA; npxG 986.44 (2026-12-05).
    assert rates.own_goal_rate == pytest.approx(40 / 1045)
    assert rates.assists_ratio == pytest.approx(942 / 680.05, rel=1e-4)
    assert rates.xa_per_npxg == pytest.approx(680.05 / 986.44, rel=1e-4)
    # By end-of-season position, FPL assists / xA (2026-12-07): GKP 5 / 2.171, DEF 237 / 182.908,
    # MID 593 / 444.415, FWD 107 / 50.556, each shrunk toward the league ratio by PRIOR_XA.
    by_pos = assists_by_position(history, RULES_FROM, CFG["premier_league_tag"],
                                 rates.assists_ratio, PRIOR_XA, POSITIONS)
    k, lg = PRIOR_XA, rates.assists_ratio
    assert by_pos.to_dict() == pytest.approx(
        {p: (a + k * lg) / (x + k) for p, a, x in [("GKP", 5, 2.171), ("DEF", 237, 182.908),
                                                   ("MID", 593, 444.415), ("FWD", 107, 50.556)]},
        rel=1e-4)


def test_2627_ratio_pools_both_seasons_under_the_current_rules() -> None:
    history = elo.load_history("2026-2027", 10, "live")
    rates = league_rates(history, POOL_SEASONS, RULES_FROM, CFG["premier_league_tag"])
    assert rates.assists_ratio == pytest.approx((942 + 243) / (680.05 + 176.97), rel=1e-4)


BLEND_READ = ("2025-2026", 5, "backtest")


@pytest.fixture
def blend_on(monkeypatch: pytest.MonkeyPatch) -> tuple[dict, LastSeason]:
    """The config with both early-season blends on (k = 6, d = 0.5) patched into minutes and
    attack, and last season for `BLEND_READ`."""
    cfg = model_config()
    cfg["minutes"]["blend_matches"] = 6
    cfg["attack"]["last_season_discount"] = 0.5
    for module in (minutes, attack):
        monkeypatch.setattr(module, "model_config", lambda: cfg)
    s = minutes.MinutesSettings.from_config(cfg, load_config(minutes.SCORING_CONFIG))
    return cfg, load_last_season(BLEND_READ[0], s.long_minutes, s.prior_strength, PENALTY_XG)


def test_attack_shares_blend_with_the_last_season_they_load(blend_on: tuple) -> None:
    cfg, last = blend_on
    want = attack.shares_from_tables(load_as_of(*BLEND_READ), BLEND_READ[1],
                                     attack.AttackSettings.from_config(cfg),
                                     CFG["premier_league_tag"], last.attack)
    got = attack_shares(*BLEND_READ)
    pd.testing.assert_frame_equal(got, want)
    assert not got.equals(attack.shares_from_tables(
        load_as_of(*BLEND_READ), BLEND_READ[1], attack.AttackSettings.from_config(cfg),
        CFG["premier_league_tag"]))


def test_attack_uses_the_minutes_components_rows_and_the_blended_shares(
        blend_on: tuple) -> None:
    """Attack's fixture returns are its core's on player_minutes' rows with the shares
    blended: minutes and attack blend with the same last season."""
    cfg, last = blend_on
    want = attack.attack_from_history(
        elo.load_history(*BLEND_READ), minutes.player_minutes(*BLEND_READ),
        team_goals(*BLEND_READ), attack.AttackSettings.from_config(cfg), RULES_FROM,
        POOL_SEASONS, load_config(minutes.SCORING_CONFIG), CFG["premier_league_tag"],
        last.attack)
    pd.testing.assert_frame_equal(attack.attack(*BLEND_READ), want)
