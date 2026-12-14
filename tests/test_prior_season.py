"""The 2024/25 prior-season build (docs/data_contract.md, "Prior seasons"), on hand-built frames:
managers, a row's club (movers), completeness, score corrections, the schema and the reader."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

from fpl.features import load_prior_season
from fpl.frames import CleanError
from fpl.prior_season import (
    PRIOR_TABLES,
    PriorRaw,
    PriorSeasonError,
    build,
    input_hash,
    write_build,
)
from fpl.schema import PRIOR_SCHEMA, check_schema

SEASON = "2024-2025"
CFG = {
    "premier_league_tag": "prem",
    "position_map": {"Goalkeeper": "GKP", "Defender": "DEF", "Midfielder": "MID", "Forward": "FWD"},
    "score_corrections": [
        {
            "match_id": "24-25-prem-b-vs-d",
            "season": SEASON,
            "upstream": [1, 2],
            "corrected": [2, 2],
            "source": "test",
        },
        {
            "match_id": "other",
            "season": "2025-2026",
            "upstream": [0, 0],
            "corrected": [1, 0],
            "source": "test",
        },
    ],
}
PEN = 0.79  # attack.penalty_xg for these tests
A, B, C, D = 1, 2, 3, 4  # team codes; ids are 10 x the code
TEAMS = pd.DataFrame(
    {
        "code": [A, B, C, D],
        "id": [10, 20, 30, 40],
        "name": ["Aaa", "Bbb", "Ccc", "Ddd"],
        "short_name": ["AAA", "BBB", "CCC", "DDD"],
    }
)


def match(
    mid: str,
    gw: int,
    day: str,
    home: int,
    away: int,
    score: tuple[int, int],
    xg: tuple[float, float] | None = (1.0, 1.0),
) -> dict:
    xg = xg or (None, None)
    return {
        "match_id": f"24-25-prem-{mid}",
        "gameweek": gw,
        "kickoff_time": f"2024-{day} 15:00:00",
        "home_team": home,
        "away_team": away,
        "home_score": score[0],
        "away_score": score[1],
        "finished": True,
        "home_expected_goals_xg": xg[0],
        "away_expected_goals_xg": xg[1],
        "home_non_penalty_xg": xg[0],
        "away_non_penalty_xg": xg[1],
    }


# m1 A v B, m2 A v D, m3 C v A, m4 B v D (upstream 1-2, corrected to 2-2).
MATCHES = pd.DataFrame(
    [
        match("a-vs-b", 1, "08-17", A, B, (2, 0)),
        match("a-vs-d", 2, "08-24", A, D, (1, 1)),
        match("c-vs-a", 3, "08-31", C, A, (0, 0)),
        match("b-vs-d", 4, "09-14", B, D, (1, 2)),
    ]
)
M1, M2, M3, M4 = MATCHES.match_id


def player(pid: int, club: int, position: str = "Midfielder") -> dict:
    return {
        "player_code": 1000 + pid,
        "player_id": pid,
        "first_name": "F",
        "second_name": f"P{pid}",
        "web_name": f"P{pid}",
        "team_code": club,
        "position": position,
    }


def row(pid: int, mid: str, started: bool = True, minutes: int = 90, **stats: float) -> dict:
    base = {
        "goals": 0,
        "assists": 0,
        "xg": 0.1,
        "xa": 0.05,
        "penalties_scored": 0,
        "penalties_missed": 0,
        "tackles": 2,
        "tackles_won": 1,
        "interceptions": 1,
        "clearances": 1,
        "blocks": 0,
        "recoveries": 3,
        "saves": 0,
    }
    return (
        {
            "player_id": pid,
            "match_id": mid,
            "minutes_played": minutes,
            "start_min": 0 if started else 90 - minutes,
        }
        | base
        | stats
    )


def squad(first_id: int, club: int, matches: list[str], starters: int = 11) -> tuple[list, list]:
    """`starters` regulars of `club`, each starting every match in `matches`."""
    players = [player(first_id + i, club) for i in range(starters)]
    rows = [row(first_id + i, m) for i in range(starters) for m in matches]
    return players, rows


def raw_season() -> PriorRaw:
    """Regulars for every club-match, with three special players:
    7, a mover ending at D: for A in m1 (off, as a substitute), m2 (A v D, before his last off
    match) and m3 (off); for D in m4. 8 ends at C: one off match, m1, which he started for A
    (A has 10 other settled starters there, B 11); then m3 for C. 9 ends at C: one off match,
    m4, as a substitute, so no club can be found. 99 is a manager with no rows."""
    pa, ra = squad(100, A, [M2, M3])  # A: 11 in m2 and m3; m1 adds 10 of them
    ra += [row(100 + i, M1) for i in range(10)]
    pb, rb = squad(200, B, [M1, M4])
    pc, rc = squad(300, C, [M3], starters=10)  # player 8 is C's 11th starter in m3
    pd_, rd = squad(400, D, [M2, M4])
    rd = [r for r in rd if not (r["player_id"] == 400 and r["match_id"] == M4)]  # 7 starts m4
    ra = [r for r in ra if not (r["player_id"] == 100 and r["match_id"] in (M2, M3))]
    special = [player(7, D), player(8, C), player(9, C), player(99, C, "Unknown")]
    rows = (
        ra
        + rb
        + rc
        + rd
        + [row(7, M1, started=False, minutes=20)]
        + [row(7, m) for m in (M2, M3, M4)]
        + [row(8, M1), row(8, M3), row(9, M4, started=False, minutes=10)]
    )
    return PriorRaw(
        matches=MATCHES,
        pms=pd.DataFrame(rows),
        players=pd.DataFrame(pa + pb + pc + pd_ + special),
        teams=TEAMS,
        playerstats=pd.DataFrame({"id": [7, 7, 7, 8], "gw": [38, 3, 5, 1]}),
    )


@pytest.fixture(scope="module")
def built():
    return build(raw_season(), SEASON, CFG, tackles_column="tackles", penalty_xg=PEN)


def clubs(built, pid: int) -> dict[str, int]:
    pm = built.tables["fact_player_match"]
    return pm[pm.player_id == pid].set_index("match_id").team_id.to_dict()


def test_tables_follow_the_contract_schema(built) -> None:
    assert list(built.tables) == list(PRIOR_TABLES)
    for name, table in built.tables.items():
        assert check_schema(table, name, PRIOR_SCHEMA[name]) == []


def test_managers_are_dropped_and_counted(built) -> None:
    dp = built.tables["dim_player"]
    assert 99 not in set(dp.player_id) and built.dropped["managers"] == 1
    assert dp.set_index("player_id").loc[7, ["team_id", "position", "player_code"]].tolist() == [
        40,
        "MID",
        1007,
    ]


def test_first_gw_is_the_players_first_playerstats_gameweek(built) -> None:
    # 7's rows are out of gameweek order; 9 has no playerstats row, so no first_gw.
    first = built.tables["dim_player"].set_index("player_id").first_gw
    assert (first[7], first[8]) == (3, 1)
    assert pd.isna(first[9]) and first.dtype == "Int64"


def test_a_manager_with_match_rows_fails() -> None:
    raw = raw_season()
    raw = PriorRaw(
        raw.matches,
        pd.concat([raw.pms, pd.DataFrame([row(99, M3)])]),
        raw.players,
        raw.teams,
        raw.playerstats,
    )
    with pytest.raises(CleanError, match="manager"):
        build(raw, SEASON, CFG, tackles_column="tackles", penalty_xg=PEN)


def test_a_movers_rows_go_to_his_old_club_until_his_last_match_without_his_new_club(built) -> None:
    # m2 is A v D: he still played for A, because m3 (without D) came after it.
    assert clubs(built, 7) == {M1: 10, M2: 10, M3: 10, M4: 40}
    mover = next(m for m in built.movers if m["player_id"] == 7)
    assert (mover["old_club"], mover["new_club"]) == (10, 40)


def test_two_common_clubs_are_settled_by_the_starters_count(built) -> None:
    # m1 is A v B: A has 10 other starters, B 11, so he started for A.
    assert clubs(built, 8) == {M1: 10, M3: 30}


def test_a_row_without_a_club_is_dropped_and_counted(built) -> None:
    assert clubs(built, 9) == {}
    assert built.dropped["club_unresolved"] == 1


def test_non_movers_play_for_their_end_of_season_club(built) -> None:
    assert set(clubs(built, 201).values()) == {20}
    assert not any(m["player_id"] == 201 for m in built.movers)


def test_started_minutes_and_the_tackles_column(built) -> None:
    pm = built.tables["fact_player_match"].set_index(["player_id", "match_id"])
    assert bool(pm.loc[(7, M2), "started"]) and not pm.loc[(7, M1), "started"]
    assert pm.loc[(7, M1), ["minutes", "tackles"]].tolist() == [20, 2]
    other = build(raw_season(), SEASON, CFG, tackles_column="tackles_won", penalty_xg=PEN).tables
    assert (
        other["fact_player_match"].set_index(["player_id", "match_id"]).loc[(7, M1), "tackles"] == 1
    )


def test_score_corrections_for_the_season_apply(built) -> None:
    fx = built.tables["fact_fixture"].set_index("match_id")
    assert fx.loc[M4, ["home_goals", "away_goals"]].tolist() == [2, 2]
    assert fx.loc[M1, ["home_team_id", "away_team_id", "tournament", "season"]].tolist() == [
        10,
        20,
        "prem",
        SEASON,
    ]
    assert fx.kickoff_utc[M1] == "2024-08-17T15:00:00Z" and fx.stats_complete.all()


def test_a_corrected_match_takes_its_team_xg_from_its_player_rows() -> None:
    # m4 (B v D) is corrected: its upstream xG (1.0 each) is replaced by its rows' xG. B's
    # player 200 took a penalty (xG 0.9 with it), so B's npxG drops one attempt's worth.
    raw = raw_season()
    pen = (raw.pms.player_id == 200) & (raw.pms.match_id == M4)
    pms = raw.pms.copy()
    pms.loc[pen, ["xg", "penalties_scored"]] = [0.9, 1]
    out = build(
        PriorRaw(raw.matches, pms, raw.players, raw.teams, raw.playerstats),
        SEASON,
        CFG,
        tackles_column="tackles",
        penalty_xg=PEN,
    )
    fx = out.tables["fact_fixture"].set_index("match_id")
    got = fx.loc[M4, ["home_xg", "home_npxg", "away_xg", "away_npxg"]].astype(float).tolist()
    assert got == pytest.approx([1.9, 1.9 - PEN, 1.1, 1.1])  # 10 x 0.1 + 0.9; 11 x 0.1
    assert fx.loc[M1, ["home_xg", "home_npxg"]].tolist() == [1.0, 1.0]  # not corrected
    assert out.xg_from_players == [M4]


def test_a_match_without_team_xg_is_not_complete_and_loses_its_rows() -> None:
    raw = raw_season()
    matches = raw.matches.copy()
    matches.loc[3, "away_expected_goals_xg"] = None
    out = build(
        PriorRaw(matches, raw.pms, raw.players, raw.teams, raw.playerstats),
        SEASON,
        CFG,
        tackles_column="tackles",
        penalty_xg=PEN,
    )
    fx = out.tables["fact_fixture"].set_index("match_id")
    assert not fx.stats_complete[M4] and pd.isna(fx.home_xg[M4]) and fx.home_goals[M4] == 2
    assert M4 not in set(out.tables["fact_player_match"].match_id)
    assert (
        out.dropped["match_not_complete"] == (raw.pms.match_id == M4).sum() - 1
    )  # 9 dropped earlier


def test_a_match_from_another_competition_fails() -> None:
    raw = raw_season()
    matches = raw.matches.assign(match_id=raw.matches.match_id.str.replace("prem", "efl-cup"))
    with pytest.raises(CleanError, match="prem"):
        build(
            PriorRaw(
                matches,
                raw.pms.assign(match_id=raw.pms.match_id.str.replace("prem", "efl-cup")),
                raw.players,
                raw.teams,
                raw.playerstats,
            ),
            SEASON,
            CFG,
            tackles_column="tackles",
            penalty_xg=PEN,
        )


# --- the reader -----------------------------------------------------------------------------


def reader_setup(tmp_path: Path, built) -> dict:
    season_dir = tmp_path / "up" / "data" / SEASON
    season_dir.mkdir(parents=True)
    (season_dir / "teams.csv").write_text("code,id\n1,10\n")
    cfg = {
        "upstream": {"checkout_path": "up", "data_dir": "data"},
        "paths": {"prior_dir": "prior"},
        "prior_seasons": [{"id": SEASON}],
    }
    write_build(
        built,
        tmp_path / "prior" / SEASON,
        {"season": SEASON, "inputs_sha256": input_hash(season_dir)},
    )
    return cfg


def test_the_reader_returns_the_four_tables(tmp_path: Path, built) -> None:
    cfg = reader_setup(tmp_path, built)
    got = load_prior_season(SEASON, cfg=cfg, root=tmp_path)
    assert list(got) == list(PRIOR_TABLES)
    pd.testing.assert_frame_equal(got["fact_player_match"], built.tables["fact_player_match"])


def test_the_reader_refuses_a_stale_missing_or_unknown_build(tmp_path: Path, built) -> None:
    cfg = reader_setup(tmp_path, built)
    with pytest.raises(ValueError, match="not a prior season"):
        load_prior_season("2025-2026", cfg=cfg, root=tmp_path)
    (tmp_path / "up" / "data" / SEASON / "teams.csv").write_text("code,id\n1,11\n")
    with pytest.raises(PriorSeasonError, match="stale"):
        load_prior_season(SEASON, cfg=cfg, root=tmp_path)
    (tmp_path / "prior" / SEASON / "build.json").unlink()
    with pytest.raises(PriorSeasonError, match="fpl.prior_season"):
        load_prior_season(SEASON, cfg=cfg, root=tmp_path)


def test_the_input_hash_covers_names_and_bytes(tmp_path: Path) -> None:
    (tmp_path / "x").mkdir()
    (tmp_path / "x" / "a.csv").write_text("1")
    first = input_hash(tmp_path)
    (tmp_path / "x" / "a.csv").rename(tmp_path / "x" / "b.csv")
    assert input_hash(tmp_path) != first
    assert json.dumps(first) and len(first) == 64
