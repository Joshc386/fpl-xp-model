"""The 2024/25 prior-season build on the real upstream checkout and beyondELO cache: the three
checks pass and the figures logged in docs/decisions.md (2026-12-07 and 2026-12-11) hold.

Nothing is written, and beyondELO is read from the cache only: the client's transport fails
the test if it is asked for a request. Skipped when the checkout or the cache is missing.
"""

from __future__ import annotations

import pytest

from fpl.beyondelo import settings_from
from fpl.beyondelo_api import Client
from fpl.ingest import ROOT, load_config, upstream_data_dir
from fpl.prior_checks import run_checks
from fpl.prior_season import beyondelo_scores, build, read_raw

SEASON = "2024-2025"
CFG = load_config(ROOT / "config" / "pipeline.yaml")
PEN = load_config(ROOT / "config" / "model.yaml")["attack"]["penalty_xg"]
SEASON_DIR = upstream_data_dir(CFG) / SEASON
CACHE = ROOT / CFG["beyondelo"]["external_dir"] / "raw" / f"matches_{SEASON}_p1.json"

pytestmark = pytest.mark.skipif(
    not (SEASON_DIR.exists() and CACHE.exists()),
    reason="no local upstream checkout or beyondELO cache",
)


def no_requests(*args, **kwargs):
    raise AssertionError("the test asked beyondELO for a request; the cache should cover it")


@pytest.fixture(scope="module")
def checked():
    scfg = next(s for s in CFG["prior_seasons"] if s["id"] == SEASON)
    raw = read_raw(SEASON_DIR)
    built = build(raw, SEASON, CFG, scfg["tackles_column"], PEN)
    client = Client(settings_from(CFG["beyondelo"], ROOT), transport=no_requests, environ={})
    beyond = beyondelo_scores(
        CFG, ROOT, SEASON, built.tables["dim_team"], len(built.tables["fact_fixture"]), client
    )
    problems, figures = run_checks(built.tables, beyond, raw.playerstats, CFG["prior_checks"])
    return built, problems, figures


def test_the_three_checks_pass(checked) -> None:
    _, problems, figures = checked
    assert problems == []
    rows = figures["player_rows"]
    assert (rows["club_matches"], rows["starters_not_11"]) == (760, 0)
    assert rows["team_xg_max_gap"] <= 0.65


def test_first_gw_is_never_after_a_players_first_match(checked) -> None:
    # decisions 2026-12-14: 51 of 2025/26's 404 returning players were listed after GW1.
    built, _, _ = checked
    t = built.tables
    first_match = (
        t["fact_player_match"]
        .merge(t["fact_fixture"][["match_id", "gw"]], on="match_id")
        .groupby("player_id")
        .gw.min()
    )
    first = t["dim_player"].set_index("player_id").first_gw
    played = first.reindex(first_match.index)
    assert played.notna().all() and (played <= first_match).all()
    assert first.min() == 1 and first.max() <= 38


def test_drops_movers_and_completeness(checked) -> None:
    built, _, _ = checked
    assert built.dropped == {"managers": 20, "club_unresolved": 4, "match_not_complete": 0}
    assert len(built.movers) == 13
    assert built.tables["fact_fixture"].stats_complete.all()


def test_the_corrected_matches_take_team_xg_from_their_player_rows(checked) -> None:
    built, _, _ = checked
    corrected = [e["match_id"] for e in CFG["score_corrections"] if e["season"] == SEASON]
    assert sorted(built.xg_from_players) == sorted(corrected) and len(corrected) == 5
    fx = built.tables["fact_fixture"].set_index("match_id")
    cvl = fx.loc["24-25-prem-chelsea-vs-liverpool"]
    assert [cvl.home_goals, cvl.away_goals] == [3, 1]
    # Palmer's penalty came after upstream's snapshot (1.10 v 0.33, no penalty xG).
    assert [cvl.home_xg, cvl.home_npxg, cvl.away_xg, cvl.away_npxg] == pytest.approx(
        [3.14, 3.14 - PEN, 1.05, 1.05]
    )
