"""The read-timing audit on a small git repository with controlled commit times: whether the
player fields each backtest read returned are upstream's master `playerstats.csv` as it stood
before the target gameweek's deadline (each player's newest row)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from backtest.snapshot_timing import deadlines, fpl_deadlines, read_timing

SEASON = "2025-2026"
FIELDS = ["ep_next", "now_cost", "status", "chance_of_playing_next_round"]
DL = pd.Series({2: pd.Timestamp("2025-08-22T17:30Z"), 3: pd.Timestamp("2025-08-29T17:30Z"),
                4: pd.Timestamp("2025-09-12T17:30Z"), 5: pd.Timestamp("2025-09-19T17:30Z")})
HEADER = "id,status,chance_of_playing_next_round,now_cost,ep_next,gw"


def master(rows: list[tuple[int, int, str, str, str, float]]) -> str:
    """(id, gw, status, chance, now_cost, ep_next) rows of the master playerstats.csv."""
    lines = [f"{i},{s},{c},{p},{e},{g}" for i, g, s, c, p, e in rows]
    return HEADER + "\n" + "\n".join(lines) + "\n"


def git(repo: Path, when: str, *args: str) -> None:
    env = {**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t",
                    *args], check=True, env=env)


def commit(repo: Path, when: str, text: str | None, **files: str) -> None:
    """Commit `text` as the master playerstats.csv (unchanged if None) and each of `files`
    (name without .csv -> text) beside it."""
    folder = repo / "data" / SEASON
    folder.mkdir(parents=True, exist_ok=True)
    if text is not None:
        files = {"playerstats": text, **files}
    for name, body in files.items():
        (folder / f"{name}.csv").write_text(body, encoding="utf-8")
    git(repo, when, "add", "-A")
    git(repo, when, "commit", "-q", "-m", when)


GW1 = [(1, 1, "a", "", "5.0", 1.0), (2, 1, "a", "", "6.0", 2.0)]
GW2 = [(1, 2, "d", "75", "5.0", 1.5), (2, 2, "a", "", "6.0", 2.5)]
GW3 = [(1, 3, "i", "0", "5.1", 0.0), (2, 3, "a", "", "6.1", 3.0)]


@pytest.fixture(scope="module")
def repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    r = tmp_path_factory.mktemp("upstream")
    subprocess.run(["git", "init", "-q", str(r)], check=True)
    commit(r, "2025-08-20T10:00:00Z", master(GW1))
    commit(r, "2025-08-27T10:00:00Z", master(GW1 + GW2))
    commit(r, "2025-09-10T10:00:00Z", master(GW1 + GW2 + GW3))
    return r


def read(rows: list[tuple[int, int, str, str, str, float]]) -> pd.DataFrame:
    """What a backtest read's dim_player holds for those master rows (prices in tenths, a
    blank chance null)."""
    return pd.DataFrame({
        "player_id": [r[0] for r in rows], "status": [r[2] for r in rows],
        "chance_next": pd.array([int(r[3]) if r[3] else None for r in rows], dtype="Int64"),
        "price_tenths": [round(float(r[4]) * 10) for r in rows],
        "ep_next": [r[5] for r in rows]})


def test_each_read_is_compared_with_the_newest_rows_before_its_deadline(repo: Path) -> None:
    # GW2's read is right; GW3's read holds GW3's own state, written after the GW3 deadline;
    # GW4's read is right.
    reads = {2: read(GW1), 3: read(GW3), 4: read(GW3)}
    got = read_timing(repo, "data", SEASON, DL, reads, FIELDS, 0.01).set_index("target")
    assert got.late.to_dict() == {2: False, 3: True, 4: False}
    assert got.loc[2, "version"] == pd.Timestamp("2025-08-20T10:00:00Z")
    assert got.loc[3, "version"] == pd.Timestamp("2025-08-27T10:00:00Z")
    assert got.loc[3, "changed_status"] == pytest.approx(0.5)
    assert got.loc[3, "changed_now_cost"] == pytest.approx(1.0)
    assert got.loc[3, "changed_chance_of_playing_next_round"] == pytest.approx(0.5)
    assert got.loc[4, "changed_ep_next"] == 0.0 and got.loc[4, "players"] == 2


def test_a_blank_chance_is_100_and_a_price_in_tenths_is_converted(
        tmp_path_factory: pytest.TempPathFactory) -> None:
    r = tmp_path_factory.mktemp("formats")
    subprocess.run(["git", "init", "-q", str(r)], check=True)
    commit(r, "2025-08-20T10:00:00Z", master([(1, 1, "a", "", "50", 1.0),
                                              (2, 1, "a", "100", "60", 2.0)]))
    reads = {2: read([(1, 1, "a", "100", "5.0", 1.0), (2, 1, "a", "", "6.0", 2.0)])}
    got = read_timing(r, "data", SEASON, DL, reads, FIELDS, 0.01).iloc[0]
    assert not got.late and got.changed_chance_of_playing_next_round == 0.0


def test_a_read_player_missing_upstream_and_a_missing_version_are_reported(repo: Path) -> None:
    dl = pd.concat([pd.Series({1: pd.Timestamp("2025-08-15T17:30Z")}), DL])
    extra = pd.concat([read(GW1), read([(9, 1, "a", "", "4.5", 0.5)])], ignore_index=True)
    got = read_timing(repo, "data", SEASON, dl, {1: read(GW1), 2: extra}, FIELDS,
                      0.01).set_index("target")
    assert got.loc[1, "late"] and got.loc[1, "note"] == "no version before the deadline"
    assert got.loc[2, "not_upstream"] == 1 and got.loc[2, "players"] == 3
    assert not got.loc[2, "late"]


def test_commits_in_the_same_second_resolve_by_history_order(
        tmp_path_factory: pytest.TempPathFactory) -> None:
    r = tmp_path_factory.mktemp("same_second")
    subprocess.run(["git", "init", "-q", str(r)], check=True)
    commit(r, "2025-08-20T10:00:00Z", master(GW1))
    commit(r, "2025-08-20T10:00:00Z", master([(1, 1, "s", "0", "5.0", 1.0), GW1[1]]))
    got = read_timing(r, "data", SEASON, DL, {2: read(GW1)}, FIELDS, 0.01).iloc[0]
    assert got.late and got.changed_status == pytest.approx(0.5)  # the later commit is read


def test_deadlines_are_the_first_league_kickoff_minus_the_offset() -> None:
    fx = pd.DataFrame({"gw": [1, 1, 2, 2], "tournament": ["prem", "prem", "efl-cup", "prem"],
                       "kickoff_utc": ["2025-08-15T19:00:00Z", "2025-08-16T11:30:00Z",
                                       "2025-08-20T10:00:00Z", "2025-08-22T19:00:00Z"]})
    got = deadlines(fx, "prem", 90)
    assert got[1] == pd.Timestamp("2025-08-15T17:30:00Z")
    assert got[2] == pd.Timestamp("2025-08-22T17:30:00Z")
    assert np.isnan(got.get(3, np.nan))


def new_repo(tmp_path_factory: pytest.TempPathFactory, name: str) -> Path:
    r = tmp_path_factory.mktemp(name)
    subprocess.run(["git", "init", "-q", str(r)], check=True)
    return r


def test_the_audit_deadline_is_the_earlier_of_the_derived_one_and_fpls(
        tmp_path_factory: pytest.TempPathFactory) -> None:
    """FPL's deadline_time (16:30) is before the derived one (17:30): a commit between them
    was after the deadline a live run had."""
    r = new_repo(tmp_path_factory, "fpl_deadline")
    commit(r, "2025-08-20T10:00:00Z", master(GW1))
    commit(r, "2025-08-22T17:00:00Z", master(GW1 + GW2))
    (r / "data" / SEASON / "gameweek_summaries.csv").write_text(
        "id,name,deadline_time\n2,Gameweek 2,2025-08-22T16:30:00+00:00\n", encoding="utf-8")
    fx = pd.DataFrame({"gw": [2], "tournament": ["prem"],
                       "kickoff_utc": ["2025-08-22T19:00:00Z"]})
    dl = deadlines(fx, "prem", 90, fpl_deadlines(r, "data", SEASON))
    assert dl[2] == pd.Timestamp("2025-08-22T16:30:00Z")
    got = read_timing(r, "data", SEASON, dl, {2: read(GW1)}, FIELDS, 0.01).iloc[0]
    assert got.version == pd.Timestamp("2025-08-20T10:00:00Z") and not got.late


def test_a_side_branch_commit_merged_after_the_deadline_is_not_picked(
        tmp_path_factory: pytest.TempPathFactory) -> None:
    r = new_repo(tmp_path_factory, "side_branch")
    commit(r, "2025-08-20T10:00:00Z", master(GW1))
    git(r, "2025-08-20T10:00:00Z", "checkout", "-q", "-b", "side")
    commit(r, "2025-08-21T10:00:00Z", master(GW1 + GW2))
    git(r, "2025-08-21T10:00:00Z", "checkout", "-q", "-")
    git(r, "2025-08-23T10:00:00Z", "merge", "-q", "--no-ff", "-m", "merge", "side")
    got = read_timing(r, "data", SEASON, DL, {2: read(GW1)}, FIELDS, 0.01).iloc[0]
    assert got.version == pd.Timestamp("2025-08-20T10:00:00Z") and not got.late


def test_a_commit_exactly_at_the_deadline_is_not_before_it(
        tmp_path_factory: pytest.TempPathFactory) -> None:
    r = new_repo(tmp_path_factory, "at_deadline")
    commit(r, "2025-08-20T10:00:00Z", master(GW1))
    commit(r, "2025-08-22T17:30:00Z", master(GW1 + GW2))
    got = read_timing(r, "data", SEASON, DL, {2: read(GW1)}, FIELDS, 0.01).iloc[0]
    assert got.version == pd.Timestamp("2025-08-20T10:00:00Z") and not got.late


def test_a_share_equal_to_late_share_is_on_time_and_just_above_is_late(repo: Path) -> None:
    one_off = read(GW1).assign(ep_next=[9.0, 2.0])  # 1 of 2 players differs: share 0.5
    on_time = read_timing(repo, "data", SEASON, DL, {2: one_off}, FIELDS, 0.5).iloc[0]
    late = read_timing(repo, "data", SEASON, DL, {2: one_off}, FIELDS, 0.4999).iloc[0]
    assert on_time.changed_ep_next == pytest.approx(0.5)
    assert not on_time.late and late.late


STATS = ("id,status,chance_of_playing_next_round,now_cost,ep_next,selected_by_percent,gw\n"
         "1,a,,5.0,1.0,12.3,1\n2,a,,6.0,2.0,0.4,1\n")
PLAYERS = ("player_code,player_id,first_name,second_name,web_name,team_code,position\n"
           "101,1,A,A,A,3,Midfielder\n102,2,B,B,B,43,{pos}\n")
TEAMS = "code,id,name,short_name\n3,1,Arsenal,ARS\n43,13,Man City,MCI\n"
ALL_FIELDS = [*FIELDS, "selected_by_percent", "team_code", "position"]


def view_read(**changes: list) -> pd.DataFrame:
    """The read's dim_player for STATS and PLAYERS (player 2 a forward), with `changes`."""
    return read([(1, 1, "a", "", "5.0", 1.0), (2, 1, "a", "", "6.0", 2.0)]).assign(
        selected_pct=[12.3, 0.4], team_id=[1, 13], position=["MID", "FWD"]).assign(**changes)


def test_club_position_and_ownership_are_compared_from_players_csv_at_the_same_commit(
        tmp_path_factory: pytest.TempPathFactory) -> None:
    """players.csv changes alone at 08-21 (player 2 becomes a forward): that commit is the
    last version before the deadline. Clubs are compared as teams.id via team_code, positions
    as GKP/DEF/MID/FWD."""
    r = new_repo(tmp_path_factory, "players")
    commit(r, "2025-08-20T10:00:00Z", STATS, players=PLAYERS.format(pos="Midfielder"),
           teams=TEAMS)
    commit(r, "2025-08-21T10:00:00Z", None, players=PLAYERS.format(pos="Forward"))
    reads = {2: view_read(), 3: view_read(team_id=[13, 13]), 4: view_read(position=["MID",
                                                                                    "MID"]),
             5: view_read(selected_pct=[12.3, 0.5])}
    dl = pd.Series({g: DL[2] for g in reads})
    got = read_timing(r, "data", SEASON, dl, reads, ALL_FIELDS, 0.01).set_index("target")
    assert got.loc[2, "version"] == pd.Timestamp("2025-08-21T10:00:00Z")
    assert got.late.to_dict() == {2: False, 3: True, 4: True, 5: True}
    assert got.loc[3, "changed_team_code"] == pytest.approx(0.5)
    assert got.loc[4, "changed_position"] == pytest.approx(0.5)
    assert got.loc[5, "changed_selected_by_percent"] == pytest.approx(0.5)
