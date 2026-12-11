"""The prior-season build's three checks (docs/data_contract.md, "Prior seasons"). Pure: each
returns its problems (empty when it passes) and the figures written to `build.json`."""

from __future__ import annotations

import pandas as pd

from fpl.beyondelo_build import reconcile, to_date


def _sides(fixture: pd.DataFrame, column: str) -> pd.Series:
    """`{side}_{column}` of every complete match, indexed by (match_id, team_id) of each side."""
    done = fixture[fixture.stats_complete]
    return pd.concat(
        [
            done.set_index(["match_id", done[f"{s}_team_id"].astype("int64").rename("team_id")])[
                f"{s}_{column}"
            ]
            for s in ("home", "away")
        ]
    ).astype("float64")


def check_scores(
    fixture: pd.DataFrame, beyond: pd.DataFrame, pm: pd.DataFrame
) -> tuple[list[str], dict]:
    """Check 1: each score equals beyondELO's (same clubs and date), and no club's players'
    goals exceed its score. `beyond` comes from `prior_season.beyondelo_scores`."""
    ours = fixture.assign(date=fixture.kickoff_utc.map(to_date)).astype(
        {"home_team_id": "int64", "away_team_id": "int64"}
    )
    _, counts, problems = reconcile(beyond, ours)
    goals = pm.groupby(["match_id", "team_id"]).goals.sum().astype("float64")
    over = goals[goals > _sides(fixture, "goals").reindex(goals.index)]
    if len(over):
        problems.append(f"players' goals exceed the club's score in {list(over.index)}")
    return problems, {
        "beyondelo": {f"{s}/{r}": n for (s, r), n in counts.items()},
        "player_goals_over_score": len(over),
    }


def check_player_rows(
    fixture: pd.DataFrame, pm: pd.DataFrame, team_xg_tolerance: float
) -> tuple[list[str], dict]:
    """Check 2: 11 starters per club-match, minutes 1-90, each row's club in its match, and
    players' xG within `team_xg_tolerance` of the club's xG."""
    problems = []
    team_xg = _sides(fixture, "xg")
    starters = (
        pm[pm.started].groupby(["match_id", "team_id"]).size().reindex(team_xg.index, fill_value=0)
    )
    if (starters != 11).any():
        problems.append(
            f"club-matches without exactly 11 starters: {starters[starters != 11].to_dict()}"
        )
    bad_minutes = pm[(pm.minutes < 1) | (pm.minutes > 90)]
    if len(bad_minutes):
        problems.append(
            f"minutes outside 1-90: {bad_minutes[['player_id', 'match_id']].to_dict('records')}"
        )
    keys = pd.MultiIndex.from_frame(pm[["match_id", "team_id"]])
    stray = pm[~keys.isin(team_xg.index)]
    if len(stray):
        problems.append(
            f"rows whose club is not in their match: "
            f"{stray[['player_id', 'match_id']].to_dict('records')}"
        )
    gap = (
        pm.groupby(["match_id", "team_id"]).xg.sum().reindex(team_xg.index, fill_value=0.0)
        - team_xg
    ).abs()
    if (gap > team_xg_tolerance).any():
        problems.append(
            f"players' xG differs from the club's by more than {team_xg_tolerance}: "
            f"{gap[gap > team_xg_tolerance].round(3).to_dict()}"
        )
    return problems, {
        "club_matches": len(team_xg),
        "starters_not_11": int((starters != 11).sum()),
        "minutes_outside_1_90": len(bad_minutes),
        "club_not_in_match": len(stray),
        "team_xg_max_gap": round(float(gap.max()), 4),
    }


def check_fpl_totals(
    pm: pd.DataFrame, playerstats: pd.DataFrame, player_tolerance: float, total_tolerance: float
) -> tuple[list[str], dict]:
    """Check 3: each player's FPL expected_goals and expected_assists at his last playerstats
    gameweek against the sums of his match rows; league totals within `total_tolerance`
    (relative to FPL's)."""
    problems, figures = [], {}
    last = playerstats.sort_values("gw").groupby("id").last()
    sums = pm.groupby("player_id")[["xg", "xa"]].sum()
    missing = sums.index.difference(last.index)
    if len(missing):
        problems.append(f"players with match rows but no playerstats row: {list(missing)}")
    both = sums.index.intersection(last.index)
    for ours, fpl in (("xg", "expected_goals"), ("xa", "expected_assists")):
        gap = (sums.loc[both, ours] - last.loc[both, fpl]).abs()
        far = gap[gap > player_tolerance]
        if len(far):
            problems.append(
                f"{ours} differs from FPL's {fpl} by more than {player_tolerance} for "
                f"{far.round(3).to_dict()}"
            )
        total, fpl_total = float(sums.loc[both, ours].sum()), float(last.loc[both, fpl].sum())
        rel = abs(total - fpl_total) / fpl_total
        if rel > total_tolerance:
            problems.append(
                f"total {ours} {total:.1f} against FPL's {fpl_total:.1f} "
                f"({rel:.2%}) exceeds {total_tolerance:.2%}"
            )
        figures[ours] = {
            "ours": round(total, 2),
            "fpl": round(fpl_total, 2),
            "relative_gap": round(rel, 5),
            "player_max_gap": round(float(gap.max()), 4),
            "players_over_tolerance": len(far),
        }
    figures["players_without_playerstats"] = len(missing)
    return problems, figures


def run_checks(
    tables: dict[str, pd.DataFrame], beyond: pd.DataFrame, playerstats: pd.DataFrame, pcfg: dict
) -> tuple[list[str], dict]:
    """All three checks on a build's tables; `pcfg` is `prior_checks` in config/pipeline.yaml."""
    fixture, pm = tables["fact_fixture"], tables["fact_player_match"]
    p1, f1 = check_scores(fixture, beyond, pm)
    p2, f2 = check_player_rows(fixture, pm, float(pcfg["team_xg_tolerance"]))
    p3, f3 = check_fpl_totals(
        pm, playerstats, float(pcfg["fpl_player_tolerance"]), float(pcfg["fpl_total_tolerance"])
    )
    return p1 + p2 + p3, {"scores": f1, "player_rows": f2, "fpl_totals": f3}
