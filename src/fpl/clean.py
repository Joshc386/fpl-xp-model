"""Cleaning: build the seven processed tables from raw frames.

Every function is pure over DataFrames: no file I/O and no reading of master files,
so the point-in-time loader can feed it one gameweek snapshot at a time. Each join is
checked for row counts, and every cleaning rule is logged in docs/decisions.md.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import pandas as pd

from fpl.complete import complete_matches
from fpl.corrections import apply_score_corrections
from fpl.fill_rows import fill_missing_rows
from fpl.frames import (
    CleanError,
    JoinError,
    checked_merge,
    map_codes,
    normalise_kickoff,
    tenths,
    to_int,
)
from fpl.ingest import RawSeason
from fpl.playergw import build_fact_player_gw
from fpl.reconcile import Reconciliation
from fpl.schema import PROCESSED_SCHEMA, fill_sources
from fpl.shots import build_fact_shot
from fpl.spells import build_spells
from fpl.validate import ValidationError, check_rule15_guards
from fpl.validate_spells import FILLED, check_shots_and_spells
from fpl.validate_tables import check_drops, check_rows_per_match

log = logging.getLogger(__name__)

# The counts of check_shots_and_spells that belong to fact_shot's reconciliation lines.
SHOT_COUNTS = ("shooter_off_pitch", "shooter_no_minutes")
# The counts FPL gives only as a sum: null on the rows filled from FPL, so nullable integers.
UNSPLIT_COUNTS = ("interceptions", "clearances", "blocks")


@dataclass
class BuiltSeason:
    """The processed tables of one season, with their reconciliation."""

    season: str
    tables: dict[str, pd.DataFrame]
    reconciliation: pd.DataFrame


def latest_kickoff_elo(fixture: pd.DataFrame) -> pd.Series:
    """Each club's most recent non-null kickoff Elo among the finished matches, by team_id."""
    done = fixture[fixture.finished]
    sides = pd.concat([
        done[["kickoff_utc", f"{side}_team_id", f"{side}_upstream_elo"]].set_axis(
            ["kickoff_utc", "team_id", "elo"], axis=1
        )
        for side in ("home", "away")
    ]).dropna(subset=["team_id", "elo"])
    latest = sides.sort_values("kickoff_utc", kind="stable").groupby("team_id")["elo"].last()
    return latest.set_axis(latest.index.astype("int64"))


def build_dim_team(teams: pd.DataFrame, fixture: pd.DataFrame) -> pd.DataFrame:
    """dim_team. `upstream_elo` is the club's latest kickoff Elo in the read (null if none).

    `teams.elo` is not used: in 2025/26 it is a later rating than the folder it sits in.
    """
    team_id = to_int(teams["id"], "teams.id")
    return pd.DataFrame({
        "team_id": team_id,
        "team_code": to_int(teams["code"], "teams.code"),
        "name": teams["name"],
        "short_name": teams["short_name"],
        "upstream_elo": team_id.map(latest_kickoff_elo(fixture)).astype("float64"),
    }).reset_index(drop=True)


def build_fact_fixture(
    matches: pd.DataFrame, teams: pd.DataFrame, season: str, prem_tag: str, complete: pd.Series
) -> tuple[pd.DataFrame, dict[str, int]]:
    """fact_fixture: every competition. Returns the table and the rows dropped by reason.

    `complete` flags complete matches, indexed like `matches`. Matches with no kickoff_time
    are dropped. Scores are kept for every finished match and xG only for complete ones; an
    unfinished match, even one with a part-played score, has them all null. Upstream Elo is
    kept for Premier League matches only: in 2025/26 a cup row's Elo is a much later rating.
    """
    has_kickoff = matches.kickoff_time.notna()
    dropped = {"no_kickoff_time": int((~has_kickoff).sum())}
    df = matches[has_kickoff].reset_index(drop=True)
    home = map_codes(df.home_team, teams, "fact_fixture home team")
    away = map_codes(df.away_team, teams, "fact_fixture away team")
    unmapped = (df.tournament == prem_tag) & (home.isna() | away.isna())
    if unmapped.any():
        raise CleanError(f"{int(unmapped.sum())} {prem_tag} matches have a team not in teams")
    finished = df.finished.fillna(False).astype(bool)
    done = complete[has_kickoff].reset_index(drop=True)

    def result(col: str, mask: pd.Series) -> pd.Series:
        return df[col].where(mask)

    out = pd.DataFrame({
        "match_id": df.match_id, "season": season, "gw": to_int(df.gameweek, "gameweek"),
        "kickoff_utc": normalise_kickoff(df.kickoff_time), "tournament": df.tournament,
        "home_team_id": home.astype("Int64"), "away_team_id": away.astype("Int64"),
        "home_upstream_elo": df.home_team_elo.where(df.tournament == prem_tag),
        "away_upstream_elo": df.away_team_elo.where(df.tournament == prem_tag),
        "finished": finished, "stats_complete": done,
        "home_xg": result("home_expected_goals_xg", done),
        "away_xg": result("away_expected_goals_xg", done),
        "home_npxg": result("home_non_penalty_xg", done),
        "away_npxg": result("away_non_penalty_xg", done),
        "home_goals": to_int(result("home_score", finished), "home_score", nullable=True),
        "away_goals": to_int(result("away_score", finished), "away_score", nullable=True),
    })
    return out, dropped


def build_dim_player(
    players: pd.DataFrame, playerstats: pd.DataFrame, teams: pd.DataFrame,
    position_map: dict[str, str],
) -> tuple[pd.DataFrame, dict[str, int]]:
    """dim_player from one snapshot of players.csv and playerstats.csv."""
    stats = playerstats.drop(columns="snapshot_gw", errors="ignore").assign(_has_stats=True)
    df = checked_merge(
        players, stats, left_on="player_id", right_on="id", how="left",
        validate="one_to_one", name="players -> playerstats",
    )
    has = df["_has_stats"].notna()
    dropped = {"no_playerstats_row": int((~has).sum())}
    df = df[has].reset_index(drop=True)
    position = df.position.map(position_map)
    if position.isna().any():
        raise CleanError(f"unknown position(s): {sorted(df.position[position.isna()].unique())}")
    team = map_codes(df.team_code, teams, "dim_player team")
    if team.isna().any():
        raise CleanError("dim_player: a player's team_code is not in teams")

    def nint(col: str) -> pd.Series:
        return to_int(df[col], col, nullable=True)

    out = pd.DataFrame({
        "player_id": to_int(df.player_id, "player_id"),
        "player_code": to_int(df.player_code, "player_code"),
        "web_name": df.web_name, "team_id": team.astype("int64"), "position": position,
        "price_tenths": tenths(df.now_cost, "now_cost"), "status": df.status,
        "chance_next": nint("chance_of_playing_next_round"), "news": df.news,
        "selected_pct": df.selected_by_percent,
        "pen_order": nint("penalties_order"), "fk_order": nint("direct_freekicks_order"),
        "corner_order": nint("corners_and_indirect_freekicks_order"), "ep_next": df.ep_next,
        "price_change_start_tenths": to_int(df.cost_change_start, "cost_change_start"),
        "price_change_gw_tenths": to_int(df.cost_change_event, "cost_change_event"),
        "transfers_in_gw": to_int(df.transfers_in_event, "transfers_in_event"),
        "transfers_out_gw": to_int(df.transfers_out_event, "transfers_out_event"),
    })
    return out, dropped


def build_fact_player_match(
    pms: pd.DataFrame, matches: pd.DataFrame, players: pd.DataFrame, teams: pd.DataFrame,
    tackles_column: str, fill_columns: list[str], complete: pd.Series,
    shots: pd.DataFrame | None = None, blank_xg_max: float = 0.0,
) -> tuple[pd.DataFrame, dict[str, int]]:
    """fact_player_match: complete matches only, with blanks filled per rule 15.

    `complete` flags complete matches, indexed like `matches`; pass the same Series given to
    `build_fact_fixture`. `players` holds the snapshots needed; a row's team is the player's
    club in the snapshot named by the row's `snapshot_gw`, which ingest sets to the gameweek
    the match was played in for a cup or European match (not the folder that files it). Rows
    are dropped, and counted, when their match has no kickoff_time, is not finished, or is
    finished but not complete, when the player is missing from that snapshot, or when his
    club there is not one of the match's clubs (`club_not_in_match`, an upstream id error or
    a mapping regression). `build_season` fails when the last two exceed their caps. A row
    for an unknown match is an error. `shots` and `blank_xg_max` go to `check_rule15_guards`.
    """
    flags = matches[["match_id", "kickoff_time", "finished", "home_team", "away_team"]].assign(
        _complete=complete, _known=True
    )
    df = checked_merge(pms, flags, on="match_id", how="left", validate="many_to_one",
                       name="playermatchstats -> matches")
    if df["_known"].isna().any():
        raise JoinError("playermatchstats -> matches: rows for unknown match_id")
    no_kickoff = df.kickoff_time.isna()
    not_finished = ~df.finished.fillna(False).astype(bool) & ~no_kickoff
    not_complete = ~df["_complete"].astype(bool) & ~no_kickoff & ~not_finished
    df = df[~no_kickoff & ~not_finished & ~not_complete].reset_index(drop=True)
    problems = check_rule15_guards(df, tackles_column, fill_columns, shots, blank_xg_max)
    if problems:
        raise ValidationError(problems)
    df = checked_merge(
        df, players[["snapshot_gw", "player_id", "team_code"]],
        on=["snapshot_gw", "player_id"], how="left", validate="many_to_one",
        name="playermatchstats -> players",
    )
    no_player = df.team_code.isna()
    wrong_club = ~no_player & (df.team_code != df.home_team) & (df.team_code != df.away_team)
    dropped = {
        "match_has_no_kickoff_time": int(no_kickoff.sum()),
        "match_not_finished": int(not_finished.sum()),
        "match_not_complete": int(not_complete.sum()),
        "player_not_in_snapshot": int(no_player.sum()),
        "club_not_in_match": int(wrong_club.sum()),
    }
    if wrong_club.any():
        rows = df[wrong_club][["player_id", "match_id"]].to_dict("records")
        log.warning("%d player-match rows dropped, club not in the match: %s", len(rows), rows)
    df = df[~no_player & ~wrong_club].reset_index(drop=True)
    return _shape_player_match(df, teams, tackles_column, fill_columns), dropped


def _shape_player_match(
    df: pd.DataFrame, teams: pd.DataFrame, tackles_column: str, fill_columns: list[str]
) -> pd.DataFrame:
    """Rename, fill (rule 15) and type the fact_player_match columns."""
    team = map_codes(df.team_code, teams, "fact_player_match team")
    if team.isna().any():
        raise CleanError("fact_player_match: a player's team_code is not in teams")
    sources = fill_sources(tackles_column)
    out = pd.DataFrame({"player_id": to_int(df.player_id, "player_id"),
                        "team_id": team.astype("int64"), "match_id": df.match_id,
                        "minutes": to_int(df.minutes_played, "minutes_played")})
    for col, src in sources.items():
        out[col] = df[src].fillna(0) if col in fill_columns else df[src]
        if col not in ("xg", "xa"):
            out[col] = to_int(out[col], col)  # an upstream row has no null count
    out["from_fpl"] = False
    out = out.astype(dict.fromkeys(UNSPLIT_COUNTS, "Int64"))
    return out[[c for c, _, _ in PROCESSED_SCHEMA["fact_player_match"]]]


def build_season(raw: RawSeason, cfg: dict) -> BuiltSeason:
    """Build all seven processed tables for a season, and reconcile them with upstream."""
    scfg = next(s for s in cfg["seasons"] if s["id"] == raw.season)
    prem, fill = cfg["premier_league_tag"], cfg["fill_zero_columns"]
    snapshot = raw.players[raw.players.snapshot_gw == raw.latest_gw]
    complete = complete_matches(raw.matches, raw.playermatchstats, raw.players, raw.teams)
    fixture, d_fix = build_fact_fixture(raw.matches, raw.teams, raw.season, prem, complete)
    fixture = apply_score_corrections(
        fixture, cfg.get("score_corrections", []), raw.season, raw.as_of_gw
    )
    dim_team = build_dim_team(raw.teams, fixture)
    dim_player, d_pl = build_dim_player(snapshot, raw.playerstats, raw.teams, cfg["position_map"])
    pmatch, d_pm = build_fact_player_match(
        raw.playermatchstats, raw.matches, raw.players, raw.teams, scfg["tackles_column"], fill,
        complete, raw.shots, cfg["validation"]["blank_xg_max_shot_xg"],
    )
    pgw, d_gw = build_fact_player_gw(
        raw.player_gameweek_stats, raw.players, raw.matches, raw.teams, raw.season, prem
    )
    spell, d_spell = build_spells(pmatch, fixture, raw, scfg, cfg)
    filled, filled_spell = fill_missing_rows(
        raw.playermatchstats, raw.player_gameweek_stats, raw.shots, fixture, pgw, prem)
    if len(filled):
        log.info("%s: %d player-match rows filled from FPL, players %s", raw.season, len(filled),
                 sorted(set(filled.player_id)))
        pmatch = pd.concat([pmatch, filled], ignore_index=True)
        spell = pd.concat([spell, filled_spell], ignore_index=True)
    shot, d_shot, c_shot = build_fact_shot(raw.shots, fixture, pmatch, prem)
    tables = {"dim_player": dim_player, "dim_team": dim_team, "fact_fixture": fixture,
              "fact_player_match": pmatch, "fact_player_gw": pgw, "fact_shot": shot,
              "fact_player_spell": spell}
    spell_problems, c_spell = check_shots_and_spells(tables, cfg)
    info = {
        "unfinished_rows_kept_with_null_results": int((~fixture.finished).sum()),
        "finished_but_not_complete": int((fixture.finished & ~fixture.stats_complete).sum()),
        "finished_prem_but_not_complete": int(
            (fixture.finished & ~fixture.stats_complete & (fixture.tournament == prem)).sum()
        ),
    }
    rec = Reconciliation(raw.season)
    rec.add("dim_team", len(raw.teams), {}, len(dim_team))
    rec.add("dim_player", len(snapshot), d_pl, len(dim_player))
    rec.add("fact_fixture", len(raw.matches), d_fix, len(fixture), info)
    rec.add("fact_player_match", len(raw.playermatchstats), d_pm, len(pmatch),
            added={FILLED: c_spell[FILLED]})
    rec.add("fact_player_gw", len(raw.player_gameweek_stats), d_gw, len(pgw))
    rec.add("fact_shot", len(raw.shots), d_shot, len(shot),
            {**c_shot, **{k: c_spell[k] for k in SHOT_COUNTS}})
    rec.add("fact_player_spell", len(pmatch), d_spell, len(spell),
            {k: v for k, v in c_spell.items() if k not in (*SHOT_COUNTS, FILLED)})
    log.info("%s: built %s", raw.season, {k: len(v) for k, v in tables.items()})
    problems = check_drops(rec.frame(), cfg["validation"]) + check_rows_per_match(
        tables, cfg["validation"]
    ) + spell_problems
    if problems:
        raise ValidationError([f"{raw.season}: {p}" for p in problems])
    return BuiltSeason(raw.season, tables, rec.frame())
