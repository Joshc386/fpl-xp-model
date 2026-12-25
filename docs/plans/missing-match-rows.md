# Plan: fill the missing player-match rows

Status: built on 2026-12-25; Josh took all three recommendations below. Follows
docs/decisions.md 2026-12-20, which raised `spells.max_starters_not_11` to 5% until this gap was
fixed. What remains is in `docs/known_gaps.md`, "Players with no per-match rows, in a double
gameweek".

**Goal:** when upstream's `playermatchstats` has no row for a player FPL says played, build his
`fact_player_match` row and his spell from FPL's per-gameweek figures.

**Done when:** the fill is built test-first, no 2026/27 club is a starter short, 2025/26's
tables hold the same values as before, `max_starters_not_11` is back to 3%, and the known gap
is reduced to what remains.

## Facts (upstream `7d8f6d2`, 2026/27 GW1-16, checked 2026-12-25)

- **Size:** 17 of 4,936 player-gameweeks with FPL minutes have no match row, all in single
  gameweeks: Mfuni (656, Coventry) 11, Tutierov (668, Sunderland) 4, J.Angulo (651, Sunderland)
  2. None of the three has a `playermatchstats` row in any competition. 2025/26 has no such case.
- **Checks today:** 11 of 320 club sides are a starter short. The 5% cap allows 16 and the 3%
  cap would allow 9.6. Each Mfuni start adds one short side and each gameweek adds one to the
  cap, so the check fails again if other missing players keep starting too.
- **What reads wrong:** `players.csv` shows 0.0 xG90 and xA90 for all three (Mfuni has played
  847 minutes). Attack gives them no history of their own, only the club-position prior.
- **FPL has the missing figures.** `player_gameweek_stats` carries `expected_goals`,
  `expected_assists`, `saves` and `penalties_missed`, never blank for a player who played.
  Against the 4,919 single-gameweek rows of 2026/27 that do exist:

  | Fill from | For | Total, fill v row | Within 0.01 |
  | --- | --- | --- | --- |
  | FPL `expected_goals` | `xg` | 489.8 v 489.3 | 98.6% |
  | His shots in `shots.csv` | `xg` | 428.8 v 489.3 | 79.8% |
  | FPL `expected_assists` | `xa` | 296.4 v 295.7 | 99.2% |
  | FPL `goals_scored` | `goals` | 434 v 434 | 100% |
  | FPL `assists` | `assists` | 405 v 307 | 98.1% |

  Shots fall short because 2026/27 leaves some shooters blank. FPL counts more assists than the
  match stats do (contract, `fpl_assists`).
- **Spells from FPL's `starts` and `minutes` work.** `starts` agrees with a spell from kickoff in
  every row. Spell ends are within 2 minutes for 99.9% of starters and 99.4% of substitutes.
  Team npxG on the pitch from such spells totals 99.9% of the real figure.
- **Prototype** (scratch script, nothing kept): all 17 rows filled. Short sides go from 11 to 0,
  `fpl_minutes_without_spell` from 17 to 0, and no check gets worse. Mfuni's own shares this
  season, before shrinkage, become 7.0% of Coventry's npxG and 6.9% of its xA on the pitch.
  Coventry's summed xA rises from 10.20 to 10.63.

## The rule

1. **Who is filled:** a player with FPL minutes > 0 in a released `fact_player_gw` row, whose
   club has exactly one Premier League fixture that gameweek, where that match is complete and
   he has no `playermatchstats` row for it. A row that exists always wins, so a later upstream
   fix replaces the fill by itself. A row the build dropped (`club_not_in_match`, say) is not
   missing and is not filled.
2. **Values:**
   - `minutes`, `goals`, `assists`, `tackles`, `recoveries`: from `fact_player_gw`.
   - `xg`, `xa`, `saves`, `pens_missed`: from the raw `player_gameweek_stats` columns above.
   - `pens_scored`: his penalty goals in `shots.csv`, as FPL has no such count. Limit: a scored
     penalty whose shooter is blank would count as open-play xG. None of the 17 is affected.
   - `interceptions`, `clearances`, `blocks`: null. FPL gives only their sum, which stays in
     `fact_player_gw.cbi`.
3. **Spell:** a starter runs from 0 to `minutes`, or to the whistle (null) at 90. A substitute
   runs from 90 − `minutes` to the whistle. Limit: a substitute who is himself taken off or sent
   off gets a spell of the right length in the wrong place.
4. **Doubles are not filled.** FPL gives one total for the two matches, and splitting it is a
   guess. They stay counted under `fpl_minutes_without_spell`, and the known gap keeps this part.
5. **Visible and capped.** `fact_player_match` gains `from_fpl` (bool, never null). The count goes
   in the reconciliation as `filled_from_fpl`, with a new cap `max_filled_from_fpl` of 1% of
   player-gameweeks with minutes, at least 5 (17 of 4,936 is 0.34%). Without the cap, a broken
   `playermatchstats` would be papered over, which `fpl_minutes_without_spell` catches today.

## Decided by Josh (2026-12-25, as recommended)

1. **xG source: FPL's `expected_goals`** (recommended), not the player's shots as the 2026-12-20
   entry proposed. This makes an exception to 2026-11-09 point 7 ("xG and xA come from upstream
   match data, not FPL's `expected_goals`") for filled rows only.
2. **Interceptions, clearances and blocks: null** (recommended), so the three columns become
   nullable. No model or backtest code reads them today, and brief rule 14 already points
   gameweek-level work at FPL's counts. The alternatives are to estimate a split or to write 0,
   and both put a made-up number in the table.
3. **Leave doubles unfilled** (recommended). The alternative is to split by minutes when that
   first matters.

## Effect on scoring and tuning

- **2025/26:** nothing is filled, so the backtest, the tuners and phase 5 of the early-season
  blend can't move. This can be built before or after phase 5.
- **2026/27:** inputs change for the three players and, slightly, for their clubs' xA and the
  league assists ratio. The holdout's goals outcome for a filled player also becomes his real
  goals instead of 0. No scoring code changes, but it goes in docs/decisions.md before any
  holdout run. This plan needs no holdout look.

## Phases, one commit each

0. **Docs, after Josh's answers and before any code:** the decisions entry; the contract
   (`fact_player_match` columns and rows, `fact_player_spell` source, checks); brief sections 4
   (a new data rule) and 5; `CONTEXT.md` **xG90 / xA90**.
1. **The fill, test first:**
   - `schema.py`: the four raw FPL columns, `from_fpl`, and the three nullable columns.
     `PRIOR_SCHEMA` reuses these columns, so keep 2024/25's as they are.
   - A new `src/fpl/fill_rows.py` for rules 1-3, called from `build_season` once
     `fact_player_gw` is built and before shots and spells. `spells.py` takes a filled row's
     spell from it, because today a row with no `playermatchstats` row raises `JoinError`.
   - `validate_spells.py` and `config/pipeline.yaml`: the count and its cap.
   - `tests/synth.py` needs the four FPL columns. The committed samples already have them.
   - Tests: starter for 90, starter taken off, substitute, penalty scorer, own goal, double,
     incomplete match, dropped row not filled, existing row wins, over the cap, and an as-of read
     equal to the full build's rows up to that gameweek.
   - Real data: every 2025/26 table keeps its values, and 2026/27 has no short side.
2. **Cap back to 3%:** `max_starters_not_11`, with its comment corrected (it says 2025/26 has 5
   sides with 12 starters; the build now counts 0). Update `docs/known_gaps.md`. Full suite in
   the background before this commit.

## Where to run it

The build and most tests run in a cloud session. Tests that need 2024/25 need the local
`data/prior/`, so the full suite runs on Josh's machine before phase 2's commit.
