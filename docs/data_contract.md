# Data contract

The canonical schema for every processed table and published output. Copied
from section 5 of docs/brief.md in phase 0 (2026-11-08) and amended on
2026-11-09 with the phase 0 findings and the phase 1 plan review (see
docs/decisions.md). From now on this
file is the contract: it overrides section 5 of the brief, and changes are
made here first.

**Changing the contract:** an agent proposes the change in its report; the
main session approves or rejects it; on approval this file (and the brief, if
affected) is updated and the change logged in docs/decisions.md before any
code changes; dependent agents are told in their next task message.

## Processed tables

Internal; Parquet in `data/processed/{season}/`, one set per season, not
committed. `player_id` and `team_id` are season-specific (brief data rule 6),
so a table never mixes seasons.

| Table | Grain | Columns |
| --- | --- | --- |
| `dim_player` | Player, current season | `player_id`, `player_code`, `web_name`, `team_id`, `position`, `price_tenths`, `status`, `chance_next`, `news`, `selected_pct`, `pen_order`, `fk_order`, `corner_order`, `ep_next`, `price_change_start_tenths`, `price_change_gw_tenths`, `transfers_in_gw`, `transfers_out_gw` |
| `dim_team` | Team | `team_id`, `team_code`, `name`, `short_name`, `upstream_elo` |
| `fact_fixture` | Match, all competitions | `match_id`, `season`, `gw`, `kickoff_utc`, `tournament`, `home_team_id`, `away_team_id`, `home_upstream_elo`, `away_upstream_elo`, `finished`, `stats_complete`, `home_xg`, `away_xg`, `home_npxg`, `away_npxg`, `home_goals`, `away_goals` |
| `fact_player_match` | Player × match | `player_id`, `team_id`, `match_id`, `minutes`, `goals`, `assists`, `xg`, `xa`, `pens_scored`, `pens_missed`, `tackles`, `interceptions`, `clearances`, `blocks`, `recoveries`, `saves`, `from_fpl` |
| `fact_player_gw` | Player × gameweek | `player_id`, `team_id`, `season`, `gw`, `points`, `minutes`, `starts`, `bonus`, `bps`, `fpl_goals`, `fpl_assists`, `yellow`, `red`, `own_goals`, `goals_conceded`, `tackles`, `cbi`, `recoveries`, `defensive_contribution`, `price_tenths`, `selected_pct`, `transfers_in`, `transfers_out` |
| `fact_shot` | Shot, Premier League complete matches | `match_id`, `shot_index`, `team_id`, `player_id`, `minute`, `added_time`, `clock`, `situation`, `outcome`, `xg`, `is_penalty`, `is_own_goal` |
| `fact_player_spell` | Player × Premier League complete match, minutes > 0 | `player_id`, `team_id`, `match_id`, `spell_start`, `spell_end`, `spell_repaired` |

### Source notes

The non-obvious mappings, verified on upstream commit 66e73ea in phase 0.
Brief section 4 lists the data rules.

- **Team keys:** in `matches.csv` and `fixtures.csv`, `home_team` and
  `away_team` are team **codes**. Map them through `teams.code` to get
  `home_team_id` and `away_team_id`. These are null for clubs outside the
  Premier League.
- **`fact_player_match.team_id`:** the player's `team_code` in the snapshot
  `players.csv` of the match's `gw`, mapped to `teams.id`. For a cup or
  European match that is the gameweek it was played in, not the folder that
  holds it; a GW0 match uses the GW1 snapshot. Don't use the master
  `team_history.csv`, because backtest mode never reads today's master files.
  - A row whose club isn't one of the match's clubs is dropped and counted
    under `club_not_in_match`, and validation checks this. Example: upstream
    id errors such as Bailey in Kairat v Arsenal.
  - The `club_not_in_match` and `player_not_in_snapshot` drops are capped
    per season in `config/pipeline.yaml`, so a club-mapping regression
    fails the run instead of silently emptying the table.
  - Why: upstream filed Palace's October 2025 Conference League tie in the
    GW30 folder, and that folder's snapshot put Guéhi at Man City.
- **Prices:** upstream `now_cost` is £m. Processed tables store
  `price_tenths` = round(`now_cost` × 10), as an integer. Published outputs
  store `price_m` = `price_tenths` / 10, to one decimal.
- **Positions:** take each season's own `players.position` and map
  Goalkeeper, Defender, Midfielder and Forward to GKP, DEF, MID and FWD.
  Positions change between seasons; 11 players were reclassified for 2026/27.
- **`dim_player.chance_next`:** `chance_of_playing_next_round`. Null means no
  concern. So does a chance of 0 with status `a`: 345-565 players a snapshot
  have it in 2025/26's GW2-10 folders, with no news, and 2026/27 has none.
  It is passed through unchanged; the minutes component reads it as no
  concern (decided 2026-11-23).
- **`dim_player.ep_next`:** in live mode, from the snapshot being loaded. In
  backtest mode, from the pre-deadline view ("Point-in-time loader"), never
  from today's master history (decided 2026-11-25).
- **`dim_player.fk_order` and `corner_order`:** `direct_freekicks_order` and
  `corners_and_indirect_freekicks_order`.
- **`dim_player.price_change_start_tenths`, `price_change_gw_tenths`,
  `transfers_in_gw` and `transfers_out_gw`:** upstream `cost_change_start`,
  `cost_change_event`, `transfers_in_event` and `transfers_out_event` from
  the snapshot being loaded, overlaid in live mode. The price changes are
  already integer tenths (brief data rule 7). Like the `fact_player_gw`
  snapshot columns, they describe the run-up to the next deadline (rule 8):
  the price change since the season started and since the last deadline,
  and the transfers made since the last deadline. Never null (decided
  2026-11-14).
- **Upstream Elo:** Premier League matches only.
  - `home_upstream_elo` and `away_upstream_elo` are `home_team_elo` and
    `away_team_elo`, the ClubElo rating at kickoff, on Premier League rows.
    They are null on cup and European rows.
  - `dim_team.upstream_elo` is each club's most recent non-null Premier
    League kickoff value among the finished matches in the read, by kickoff
    time, and null if there is none.
  - These are upstream ClubElo exactly as provided: no filling, null from
    2026/27 GW3.
  - **Where they are before-match ratings** (checked 2026-11-12 and 13,
    brief data rule 12): in 2025/26 only at GW1-26 and GW33. GW27-32 are
    stuck at each club's GW26 value. From GW34 every value is ClubElo's
    end-of-season rating (after GW38), so it includes later results. The
    2026/27 GW1-2 values repeat that end-of-season rating. The Elo component
    uses these values only as seeds and, where they are before-match
    ratings, as its tuning target.
  - The model's own Elo ratings are the Elo component's output, not a
    processed-table column (brief data rule 12).
  - **Why not cup rows:** in 2025/26 their Elo isn't the kickoff rating.
    Bournemouth's 26 August 2025 EFL Cup tie shows 1871.97, which it reached
    only at Premier League kickoffs in GW34-38, against 1804-1808 at its
    GW1-2 kickoffs.
  - **Why not `teams.elo`:** in 2025/26 its value in folders GW1-25 equals
    clubs' GW26-30 kickoff Elo. Either source would leak into early
    backtests.
- **`fact_fixture.gw`:** for a Premier League fixture, upstream's gameweek
  (its folder). For a cup or European match, the gameweek it was played in:
  the latest gameweek whose deadline is at or before kickoff, or 0 before
  the GW1 deadline, with deadlines derived as in the loader section.
  - Why: upstream files these in a later folder, one later throughout
    2026/27 and up to 26 later in 2025/26. Using the folder would break
    "gameweek up to as-of" for cup rows.
- **`fact_fixture`:** `kickoff_utc` comes from `kickoff_time`. That is UTC,
  naive in 2026/27 and offset-stamped in 2025/26, so normalise to ISO 8601
  with `Z`. `home_xg` is `home_expected_goals_xg`, `home_npxg` is
  `home_non_penalty_xg` and `home_goals` is `home_score`; the same applies to
  away.
- **`fact_fixture.finished` and `stats_complete`:** `finished` is upstream's
  `finished`. `stats_complete` marks a complete match: finished, with both
  team xG values present, and with `playermatchstats` rows for each club that
  has a Premier League `team_id` (brief data rule 9). Upstream's
  `stats_processed` and `player_stats_processed` flags aren't used.
  - `home_goals` and `away_goals` are kept for every finished match, and
    null otherwise, even if upstream shows a part-played score.
  - A finished match's `home_goals` and `away_goals` can be replaced by a
    cited entry in `config/pipeline.yaml` `score_corrections` (brief data
    rule 16). The build fails if upstream's score no longer equals the
    entry's upstream score (decided 2026-11-17).
  - The xG and npxG columns are kept only for complete matches.
  - Unfinished matches stay in the table, because fixture difficulty needs
    future fixtures.
- **`fact_fixture` dropped rows:** matches with no `kickoff_time` are dropped
  and counted under that reason. All 40 at upstream `0206600` are 2025/26
  cup and European matches (36 played), which the model doesn't need.
  Validation fails if a Premier League match has no kickoff time.
- **`fact_player_match.minutes`:** `minutes_played`.
- **`fact_player_match.tackles`:** FPL's tackle measure. That is
  `tackles_won` in 2026/27, where total `tackles` is null, and `tackles` in
  2025/26.
- **`fact_player_match` other columns:** `pens_scored` and `pens_missed` come
  from `penalties_scored` and `penalties_missed`.
- **`fact_player_match` rows:** complete matches only; rows from a finished
  match that isn't complete are dropped and counted. Rows whose match has no
  `kickoff_time` are dropped and counted under `match_has_no_kickoff_time`
  (749 in 2025/26 at upstream `ac8be9c`, all cup and European). A row whose player is
  missing from that gameweek's snapshot `players.csv` is dropped and counted
  under `player_not_in_snapshot`.
- **`fact_player_match` blanks:** blanks mean zero (brief data rule 15). In
  complete matches, blanks in `goals`, `assists`, `xg`, `xa`, `pens_scored`,
  `pens_missed`, `tackles`, `interceptions`, `clearances`, `blocks`,
  `recoveries` and `saves` are filled with 0. This includes 0-minute rows
  (unused substitutes), which are kept. A blank `xg` beside `total_shots` > 0
  fails the run unless it is a rounded zero (decided 2026-12-30): `shots.csv`
  has exactly `total_shots` rows for the player in that match, each with an
  xG, adding up to less than `validation.blank_xg_max_shot_xg`
  (config/pipeline.yaml, 0.005).
- **`fact_player_match` rows filled from FPL** (`from_fpl` true; brief data rule 17, decided
  2026-12-25): upstream has no `playermatchstats` row at all for a few players FPL says played.
  - **Who:** a player with `minutes` > 0 in a `fact_player_gw` row, whose club has exactly one
    Premier League fixture that gameweek, where that match is complete and he has no
    `playermatchstats` row in any Premier League match of the gameweek. So an upstream row
    always wins, even one the build drops (`club_not_in_match`, say). `team_id` is the
    `fact_player_gw` row's.
  - **Values:** `minutes`, `goals` (`fpl_goals`), `assists` (`fpl_assists`), `tackles` and
    `recoveries` from `fact_player_gw`; `xg`, `xa`, `saves` and `pens_missed` from
    `player_gameweek_stats` (`expected_goals`, `expected_assists`, `saves`,
    `penalties_missed`); `pens_scored` is his goals from penalties in `shots.csv`.
  - `interceptions`, `clearances` and `blocks` are null on these rows and only there: FPL gives
    only their sum (`fact_player_gw.cbi`).
  - A double gameweek is never filled, because FPL gives one total for both matches.
  - Counted in the reconciliation as `filled_from_fpl` (line `added`) and capped (`spells.max_filled_from_fpl`), so a broken
    `playermatchstats` still fails the run.
- **Goals conceded:** upstream's `team_goals_conceded` and goalkeeper-only
  `goals_conceded` in `playermatchstats` aren't used. `team_goals_conceded`
  is the whole-match figure for unused substitutes and for most 2025/26
  GW1-25 substitutes, and has 241 genuine gaps in 2025/26. Use
  `fact_player_gw.goals_conceded` instead.
- **`fact_player_gw` minutes:** `minutes` is FPL's own value from
  `player_gameweek_stats`, which sets the 60-minute threshold. It is not
  `minutes_played`.
- **`fact_player_gw` other columns:** `points` is `event_points`, and `yellow`
  and `red` are `yellow_cards` and `red_cards`. `tackles`, `cbi`
  (`clearances_blocks_interceptions`), `recoveries` and
  `defensive_contribution` are FPL's own counts. `goals_conceded` is FPL's
  own goals conceded while on the pitch. `transfers_in` and `transfers_out`
  are `transfers_in_event` and `transfers_out_event`.
- **`fact_player_gw` snapshot columns:** `price_tenths`, `selected_pct`,
  `transfers_in` and `transfers_out` describe the run-up to the *next*
  gameweek's deadline (brief data rule 8). Row g is known when predicting
  g+1, never g. `transfers_in` and `transfers_out` count transfers made for
  g+1.
- **`fact_player_gw.team_id`:** the player's `team_code` in that gameweek's
  snapshot `players.csv`, mapped to `teams.id`, the same club the row gate
  uses. It is null for a player missing from that snapshot.
- **`fact_player_gw` rows:** a player's gameweek row is kept only once every
  Premier League fixture their club has in that gameweek is finished. The
  club comes from that gameweek's snapshot `players.csv`. Other rows are
  dropped and counted under `club_fixture_not_finished`, and reappear once
  the fixtures finish. A club with no fixture in the gameweek (a blank
  gameweek) keeps its rows. A player missing from that gameweek's snapshot
  has no club, so his row is held until every Premier League fixture in the
  gameweek is finished (players added to FPL mid-gameweek).
  - Why: FPL publishes a row for every player while a gameweek is being
    played. A player whose match is still to come would read as 0 minutes
    and 0 points.
  - The gate is `finished`, because FPL's own figures don't depend on
    upstream's match stats.
  - A released row can still be provisional for some hours: FPL keeps
    adjusting bonus, BPS and occasionally points. The next run corrects it,
    and backtests read final folders.
- **`fact_player_gw.fpl_goals` and `fpl_assists`:** FPL's own
  `goals_scored` and `assists` from `player_gameweek_stats`. Integers, never
  null, under the table's row gate. They are FPL's counts, not upstream's
  match-stats `fact_player_match.goals` and `assists`. The two agree in
  2025/26 but not in 2026/27: 243 FPL assists against 179 in the match stats
  over GW1-10 (decided 2026-11-23).
- **`fact_shot`:** from `GW{x}/shots.csv`. Key (`match_id`, `shot_index`).
  - **Rows:** Premier League complete matches in the read only (decided
    2026-11-23). Cup and European shots aren't built: 2026/27 has none, and
    1,270 of 2025/26's 2,625 have no player.
  - `team_id`: the shot's club, from `is_home` through the match's
    `home_team_id` and `away_team_id`.
  - `player_id`: FPL's id. Null when upstream's is blank, and on own goals.
    Blank rows are kept, because their team and clock still count towards
    team xG on the pitch. There were 314 of 2,738 in 2026/27 at upstream
    `ac8be9c` (10.5% of shot xG) and none in 2025/26 (`docs/known_gaps.md`).
  - `clock`: the match clock as a number. It is `minute`, except that
    `minute` 90 with added time is 90 + `added_time`, and `minute` 45 with
    added time is 45.5 (first-half stoppage, before the second half's 46).
    `added_time` is a nullable integer.
  - `is_penalty`: `situation` is `penalty`. Upstream's penalty xG is 0.7884
    in every such row of both seasons.
  - `is_own_goal`: the shooter's `fact_player_match.team_id` differs from
    the shot's `team_id`. 2026/27 files own goals as shots credited to the
    side that benefits (13 at `ac8be9c`); 2025/26 leaves 40 of its 42 out.
  - Kept but counted by reason: `player_blank`, `own_goal` and
    `shooter_not_in_player_match`.
  - Not kept: `xgot`, the coordinates, body part and goal-mouth fields.
- **`fact_player_spell`:** one row per `fact_player_match` row of a Premier
  League complete match with `minutes` > 0, so an unused substitute has no
  spell (brief data rule 2). `team_id` is that row's `team_id`.
  - `spell_start` and `spell_end` are on the `fact_shot.clock` scale.
    `spell_start` is 0 for a starter. A null `spell_end` means the player
    was on at the final whistle. A player is on the pitch for a shot when
    `spell_start` ≤ `clock` ≤ `spell_end`, both ends included.
  - **Source by season** (`spell_source` in `config/pipeline.yaml`, decided
    2026-11-23):
    - 2025/26, `incidents.csv`: the start is the substitution bringing him
      on; the end is the substitution taking him off, or a red or second
      yellow card. Its `start_min` and `finish_min` can't be used, because
      157 of 380 Premier League matches hold no substitution times.
    - 2026/27, `playermatchstats`: the start is `start_min`, and the end is
      `finish_min` when it is below 90, null otherwise. There is no
      `incidents.csv`.
  - **Repair rule** (narrowed on 2026-11-24): where a spell's minutes inside
    90 (min(end, 90) − min(start, 90)) differ from `minutes_played` by more
    than the tolerance, the end becomes start + `minutes_played`, and
    `spell_repaired` is true, unless an incident gave the end. An end from a
    2025/26 substitution or dismissal incident is never repaired; the
    mismatch is only counted. An example is a first-half red card at 45.5,
    whose FPL minutes (49-51) include stoppage time. In 2026/27, 14 of the
    15 repairs at `ac8be9c` are sent-off players whose `finish_min` reads
    full time.
  - **A 2025/26 substitute with no "on" incident** takes his start from
    `start_min` only where the resulting spell needs no repair, that is,
    where it fits his `minutes_played` within the tolerance. Otherwise his
    start is unknown, so the spell is dropped and counted under
    `spell_start_unknown`, never guessed or repaired (tightened on
    2026-11-24). At `ac8be9c` there are 5 such substitutes, each with 1
    minute. Three have a `start_min` of 95-96 that fits. Two (players 345
    and 605) have a `start_min` of 4 and 3 beside a `finish_min` of 90, so
    they are dropped.
    - **Who counts as such a substitute:** a player with no "on" incident
      whose spell from kickoff contradicts his minutes. That includes one
      with a later "off" or dismissal incident, who takes `start_min` only
      where it is above 0 and fits; otherwise he keeps his start of 0, as a
      starter sent off does. A starter whose "off" incident is missing
      can't be told apart, so he is dropped too. Upstream never loses the
      player going off (0 of 3,132 Premier League substitutions in
      2025/26), and 2026/27 and live reads don't use incidents (accepted
      2026-11-24).
  - **Limit:** in 2026/27, a player substituted in stoppage time counts as
    on until the whistle.
  - **A row filled from FPL** (`from_fpl`, either season) takes its spell from FPL's `starts`
    and `minutes`: a starter from 0 to `minutes`, or to the whistle (null) at 90; a substitute
    from 90 − `minutes` to the whistle. `spell_repaired` is false. A substitute later taken off
    or sent off gets a spell of the right length in the wrong place (decided 2026-12-25).
- **Checks on `fact_shot` and `fact_player_spell`:** in two groups, so that
  the validator's perturbation test, which corrupts `matches.csv` and
  `fixtures.csv`, still works.
  - **On every read**, using only `shots.csv`, `incidents.csv`,
    `playermatchstats`, `player_gameweek_stats` and `stats_complete`:
    - hard checks: unique keys, `xg` in [0, 1], `minute` 1-90, only known
      `situation` and `outcome` values (a new one fails the run), shot rows
      for every complete Premier League match, and no spell for an unused
      substitute;
    - counted by reason and capped per season: spells against
      `minutes_played` (the repair), spells against FPL gameweek minutes,
      FPL minutes without a spell, rows filled from FPL (against the
      player-gameweeks with FPL minutes), 11 starters per club per match, and
      shooters off the pitch at their shot or with a 0-minute player-match
      row (`shooter_off_pitch` and `shooter_no_minutes`, under one cap).
  - **At pipeline build only** (`run_pipeline` on the real checkout, never
    inside `load_as_of`), against `matches.csv`: penalty shot xG against
    team xG minus non-penalty xG, shot counts against `total_shots`, goal
    shots against the score, and shot xG against team xG per side, with its
    season ratio and mean difference. The shot xG checks are loose, because
    the shots file and `matches.csv` carry two xG measures from the same
    provider.
  - Tolerances and caps live in `config/pipeline.yaml`. Their starting
    values are logged in `docs/decisions.md` (2026-11-23). Each cap also
    allows at least 5 rows (`always_allowed`), as the dropped-row caps do,
    so that one stray row can't fail a small early-season read (approved
    2026-11-24).
- **`dim_player`:** the latest snapshot of the season's players, so fact
  tables may hold a `player_id` that isn't in it (players who left). A player
  with no `playerstats` row is dropped and counted under
  `no_playerstats_row`.
- **`season`:** upstream's folder name, for example `2025-2026`.

### Outside sources

Not built by the pipeline and never a model input. Parquet in
`data/external/{source}/{season}.parquet`, not committed (decided
2026-11-17).

| Table | Grain | Columns |
| --- | --- | --- |
| `ext_beyondelo` | Team × Premier League match, 2025/26 and 2026/27 | `team_id`, `match_id`, `season`, `gw`, `kickoff_utc`, `home`, `beyondelo_before`, `beyondelo_after`, `promoted`, `beyondelo_match_id` |

- **`ext_beyondelo`:** beyondELO's club rating before and after each match,
  pulled once through its API (`python -m fpl.beyondelo`) for Josh's
  outside-source Elo check (brief section 7). `team_id` and `match_id` are
  ours, so rows join to `fact_fixture` and `elo_ratings.csv`. `promoted` is
  true when the club isn't among the previous season's Premier League teams
  in upstream's teams files. Raw API responses are cached in
  `data/external/beyondelo/raw/`, and the match counts by reason, both
  directions, go to `data/external/beyondelo/reconciliation.csv`. The data is CC BY 4.0: anything derived
  from it that is published credits "beyondELO (https://beyondelo.com)".
- **Read path:** through `fpl.beyondelo`'s own reader, not `load_as_of`. It
  is a check, not a model input, and each before-match rating is fixed when
  the match is played.

### Prior seasons

Seasons read only as a later season's last season, for player priors (the early-season blend,
brief section 6, "Horizon and aggregation"; phase 2 plan points 3-4). Never an Elo, team goals
or league-rate input, and never read through `load_as_of`: the whole season is before any
read that uses it. Only 2024/25 (decided 2026-12-07). Built by `python -m fpl.prior_season`
into `data/prior/{season}/` (Parquet plus `build.json`), not committed. Listed under
`prior_seasons` in config/pipeline.yaml, not `seasons`, so nothing that loops over the
pipeline's seasons sees it.

| Table | Grain | Columns |
| --- | --- | --- |
| `dim_team` | Team | `team_id`, `team_code`, `name`, `short_name` |
| `dim_player` | Player, end of season | `player_id`, `player_code`, `web_name`, `team_id`, `position`, `first_gw` |
| `fact_fixture` | Premier League match | `match_id`, `season`, `gw`, `kickoff_utc`, `tournament`, `home_team_id`, `away_team_id`, `finished`, `stats_complete`, `home_xg`, `away_xg`, `home_npxg`, `away_npxg`, `home_goals`, `away_goals` |
| `fact_player_match` | Player × complete match, minutes > 0 | `player_id`, `team_id`, `match_id`, `minutes`, `started`, `goals`, `assists`, `xg`, `xa`, `pens_scored`, `pens_missed`, `tackles`, `interceptions`, `clearances`, `blocks`, `recoveries`, `saves` |

- **Sources:** upstream's `data/2024-2025/`: `matches/GW*/matches.csv`,
  `playermatchstats/GW*/playermatchstats.csv`, `players/players.csv` (one end-of-season
  snapshot), `teams/teams.csv`, and `playerstats/playerstats.csv` (check 3 and `first_gw`).
- **Ids:** `player_id` and `team_id` are 2024/25's own; join to other seasons on
  `player_code` and `team_code`. Columns mean what they mean in the season tables above.
- **`dim_player`:** `players.csv` with `position_map`. Its 20 managers (position `Unknown`, for
  FPL's 2024/25 assistant manager chip) are dropped and counted; a manager with match rows
  fails the build. `team_id` is the end-of-season club. `first_gw` is the first gameweek with
  a `playerstats.csv` row for the player, when FPL first listed him: the early-season blend's
  rate denominators start there (decided 2026-12-14). A player with match rows but no
  `playerstats` row already fails check 3; one with neither gets a null `first_gw`.
- **`fact_fixture`:** `score_corrections` entries for the season apply, as in the season
  tables. `stats_complete` follows the season tables' rule (finished, both team xG values,
  player rows for both clubs).
- **Team xG of a corrected match:** a match with a `score_corrections` entry for the season
  takes its team xG from its `fact_player_match` rows, since a wrong upstream score means
  upstream's match row is not final: each side's `xg` is the sum of its rows' `xg`, and its
  `npxg` is that sum minus its rows' penalty attempts (`pens_scored` + `pens_missed`) ×
  `attack.penalty_xg` (config/model.yaml). Only complete matches; others keep blank xG.
- **`fact_player_match`:** complete matches only. Upstream lists only players who played, so
  there are no 0-minute rows (2025/26 has them). `started` is `start_min` = 0. `tackles` is
  upstream `tackles`, as in 2025/26 (2024/25 has both columns, with `tackles` >= `tackles_won`
  on every row). No blanks to fill: every listed column is populated.
- **A row's club:** upstream gives each player only his end-of-season club E. A player with no
  match outside E's matches plays every row for E. A mover (13 in 2024/25) has rows in
  matches without E: his old club O is the one club common to all of them, and his rows up to
  and including the last of them go to O, later rows to E. If two clubs are common to them
  (a single such match), O is the one that has 10 starters in that match without him, which
  needs him to have started. A row left without a club (O not found, or an O row whose match
  lacks O) is dropped and counted.
- **Checks; any breach fails the build and nothing is written:**
  1. *Scores:* every match's score equals beyondELO's for the same clubs and date (pulled once
     through `fpl.beyondelo`'s client, cached in `data/external/beyondelo/raw/`, about 4
     requests; key from `BEYONDELO_API_KEY`), and no club's players' goals exceed its score.
     A wrong upstream score needs a cited `score_corrections` entry.
  2. *Player rows:* exactly 11 starters per club per match; minutes 1-90; each row's club is
     one of its match's two clubs; each club-match's players' xG is within
     `prior_checks.team_xg_tolerance` of the club's xG.
  3. *FPL's season figures:* each player's FPL `expected_goals` and `expected_assists` at his
     last `playerstats.csv` gameweek are within `prior_checks.fpl_player_tolerance` of the sums
     of his match rows, and the league totals within `prior_checks.fpl_total_tolerance`
     (relative). Players with match rows but no `playerstats` row fail it. Replaces the FPL
     API pull, which FPL's terms forbid (clause 28(d); decided 2026-12-07).
- **`build.json`:** the season, upstream's checkout commit, a SHA-256 over the season's input
  files, the row counts, every drop by reason, the movers and their clubs, the matches whose
  team xG came from player rows, and each check's figures.
- **Read path:** `load_prior_season(season)` in `src/fpl/features.py` returns the four tables.
  It refuses a season not in `prior_seasons`, a missing build, and a build whose input hash
  differs from the checkout's files (rebuild: no requests once the beyondELO cache exists).

## Published outputs

CSV in `outputs/`, committed, read by Excel.

| File | Grain | Columns |
| --- | --- | --- |
| `players.csv` | Player | `player_id`, `web_name`, `team`, `position`, `price_m`, `status`, `chance_next`, `news`, `selected_pct`, `minutes`, `starts`, `total_points`, `ppg`, `xg90`, `xa90`, `dc90`, `pen_taker`, `net_transfers_gw`, `price_change_gw`, `price_change_start` |
| `projections.csv` | Player × gameweek (next 5; no row for a blank gameweek) | `player_id`, `gw`, `opponent`, `home`, `exp_minutes`, `p_start`, `p_60`, `xg`, `xa`, `p_cs`, `exp_gc`, `xp_appear`, `xp_goals`, `xp_assists`, `xp_cs`, `xp_gc`, `xp_dc`, `xp_saves`, `xp_bonus`, `xp_cards`, `xp_total`, `low_confidence` |
| `player_summary.csv` | Player × horizon (1–5) | `player_id`, `horizon`, `xp_next`, `xp_horizon`, `replacement_xp`, `xp_above_repl`, `value_per_m`, `xp_per_m`, `ep_next_fpl` |
| `fixture_difficulty.csv` | Team × fixture (gameweeks in the next 5) | `team_id`, `team`, `match_id`, `gw`, `opponent_id`, `opponent`, `home`, `lambda_for`, `lambda_against`, `p_cs` |
| `elo_ratings.csv` | Team × Premier League match, 2025/26 and 2026/27 | `team_id`, `match_id`, `season`, `gw`, `kickoff_utc`, `elo_before`, `elo_after` |
| `optimal_squads.csv` | Horizon × budget × player | `horizon`, `budget_m`, `player_id`, `role` (XI or bench), `bench_order`, `is_captain`, `is_vice`, `xp_next`, `xp_horizon` |
| `meta.csv` | One row | `run_utc`, `upstream_commit`, `current_gw`, `next_gw`, `next_deadline_utc`, `model_version`, `max_horizon`, `backtest_mae_model`, `backtest_mae_ep_next`, `status` |

- **`fixture_difficulty.csv`:** a double gameweek has two rows for a team, and
  a blank gameweek has none. The workbook sums a gameweek's rows and shows a
  dash where there are none. `team` and `opponent` are the clubs'
  `dim_team.short_name`, so the workbook needs no join (decided 2026-11-14).
- **`players.csv`:** `net_transfers_gw`, `price_change_gw` and
  `price_change_start` come from `dim_player` and are never null. `team` is
  the club's `dim_team.short_name`, as in `fixture_difficulty.csv`.
- **`projections.csv`:** in a double gameweek, `opponent` lists both
  opponents.
- **`elo_ratings.csv`:** an analysis output for Josh's comparison with an
  outside Elo source. The workbook doesn't load it. It holds finished Premier
  League matches only, from the Elo component, 2025/26 onwards, and
  `export.py` writes it.
- **`fixture_difficulty.csv`** comes from the Elo goals model in phase 1, and
  `export.py` writes it.
- **`meta.csv`:** `current_gw` is the as-of gameweek. `max_horizon` is the
  number of gameweeks projected (5, from `config/model.yaml`).
  `model_version` comes from `config/model.yaml` (for example `0.1.1-elo`)
  and stamps every CSV the run publishes. `status` is always `ok`, because
  a failed run publishes nothing (brief section 11).
- **Gameweeks:** the next gameweek is the first gameweek whose deadline is
  after the run time. A gameweek whose deadline has passed never appears in
  the outputs (`CONTEXT.md`).

## Conventions

- Column names in snake_case.
- Published prices in £m to one decimal place (`price_m`). Processed tables
  hold integer tenths of £m (`price_tenths`, 55 = £5.5m), and code does all
  price arithmetic in tenths.
- Times in UTC, ISO 8601.
- One row per key, no duplicates.
- In published outputs, nulls only in `news`, `chance_next`, `value_per_m`
  (null for minimum-priced players), and `backtest_mae_model` and
  `backtest_mae_ep_next` (null only until the first backtest).
- Processed tables may also be null in `home_team_id` and `away_team_id`
  (non-Premier League clubs), and in the `upstream_elo` columns.
  - `fact_fixture`: `home_goals` and `away_goals` may be null when `finished`
    is false; `home_xg`, `away_xg`, `home_npxg` and `away_npxg` when
    `stats_complete` is false. `home_npxg` and `away_npxg` may also be null
    on complete cup and European matches (five 2025/26 EFL Cup matches). A
    complete Premier League match without npxG fails validation.
  - `dim_player`: `chance_next`, `news`, `pen_order`, `fk_order`,
    `corner_order` and `ep_next` may be null. A null order means the player
    isn't on that order.
  - `fact_player_gw`: `team_id` may be null for a player missing from that
    gameweek's snapshot.
  - `fact_player_match`: `interceptions`, `clearances` and `blocks` may be null, only where
    `from_fpl` is true.
  - `fact_shot`: `player_id` may be null (blank upstream, or an own goal),
    and so may `added_time`.
  - `fact_player_spell`: `spell_end` may be null (on at the final whistle).

## Point-in-time loader

Outside the data-engineer's own code, every agent reads data through
`load_as_of(season, as_of_gw, mode)` in `src/fpl/features.py`. It is the main
guard against leakage.

- **Signature:** `load_as_of(season, as_of_gw, mode, *, cfg=None,
  root=ROOT)`, with `mode` either `"backtest"` or `"live"`.
- **Returns** the seven processed tables, keyed by table name, with the
  columns above. `fact_shot` and `fact_player_spell` are read from gameweek
  folders up to `as_of_gw` only, hold only the complete Premier League
  matches in the read, and live mode overlays neither (decided 2026-11-23).
- **What an as-of read holds:** a read at as-of g holds every match with
  `gw` up to g, in any competition.
  - Because a cup or European match's `gw` is the gameweek it was played
    in, this includes every cup match that kicked off before the GW g+1
    deadline, whichever folder upstream filed it in.
  - Upstream files a midweek tie in the next gameweek's folder (all of
    2026/27 so far), and the minutes model needs those minutes.
  - **The deadline:** GW g+1's deadline is its first Premier League kickoff
    minus `deadline_offset_minutes` (90, in `config/pipeline.yaml`). This
    matches FPL's `deadline_time` for all 76 gameweeks of 2025/26 and 2026/27
    and needs no master file. At as-of 38, every match counts.
    - **A gameweek with no Premier League fixture** (wholly postponed, as
      in 2022/23 GW7) takes the previous gameweek's last Premier League
      kickoff as its deadline. That is never later than FPL's, so a cup tie
      can only be dated late, never early. Its folder may hold no matches
      without failing validation, as long as the season's Premier League
      count is within bounds.
    - Validation fails if the derived deadlines don't strictly increase.
- **Backtest mode:** the processed tables as they stood at the end of
  `GW{as_of_gw}`, built from that snapshot and the folders it needs.
  - It never reads today's master files. `dim_player` comes from the
    pre-deadline view (below).
  - It never returns a result, xG, upstream Elo, player row, shot or spell
    from a match outside the read.
  - **`dim_player`: the pre-deadline view** (phase 2 task 3, decided
    2026-11-25 with `/grill-with-docs`). At as-of g, from 1 to 37:
    - **Source:** `dim_player` is built from upstream's master `players.csv`
      and each player's newest `playerstats.csv` row (the highest `gw`) at the
      last commit on the checkout's first-parent line before the GW g+1
      deadline, by the same cleaning rules as the snapshot's `dim_player`.
      A side-branch commit merged later wasn't on upstream's main line before
      the deadline, so a live run couldn't have seen it (decided 2026-11-27).
    - **The deadline it uses** is the earlier of the derived deadline (above)
      and FPL's `deadline_time` in the checkout's `gameweek_summaries.csv`.
      A gap between them is logged. Each row stores it as `deadline_utc`, so
      a read can check it without opening a master file (decided 2026-11-27).
      They agree in all 74 gameweeks of 2025/26 and 2026/27 so far; a first
      fixture postponed on the day would put the derived one late.
    - **Each source rule is checked for all of GW2-38 of both seasons,** not
      a sample (decided 2026-11-27). Every column comes from there:
      club, position, status, chance of playing, news, price, ownership,
      set-piece orders, `ep_next` and the price and transfer counts.
    - **Players:** a player in the as-of read but not in the view is dropped
      from `dim_player` and counted (2025/26's rewritten snapshots hold up to
      60). A player in the view but not in the read is kept, because the
      view is what upstream held before the deadline (2026/27's view holds 6,
      26 and 2 such players at as-of 1-3; decided 2026-11-26). Both counts
      are logged. The fact tables are unchanged.
    - **A deadline after the checkout's newest commit** uses that commit,
      and its rows are flagged `checkout_ends_early`. The harness leaves
      flagged gameweeks out of anything it scores. Pulling upstream rebuilds
      them.
    - **As-of 0** stays empty (`docs/known_gaps.md`), so GW1 stays
      unpredictable. **As-of 38** has no next deadline and keeps the GW38
      snapshot's `dim_player`.
    - **Built by its own command** from the checkout's git history (a full
      clone), never by `run_pipeline` or `update.yml`. It is stored under
      `data/` (never committed), outside upstream's checkout and outside any
      folder `run_pipeline` rebuilds, as a table `dim_player_deadline`: the
      `dim_player` columns, plus `gw` (the gameweek whose deadline it
      describes), `deadline_utc`, `upstream_commit`, `commit_utc` and
      `checkout_ends_early`,
      keyed on (`gw`, `player_id`). The path is
      `data/pre_deadline/{season}.parquet` (`paths.pre_deadline_dir` in
      `config/pipeline.yaml`), with `{season}.json` recording the checkout
      commit it was built from and the flagged gameweeks. The JSON is
      written last, so a table without it counts as missing.
    - **Another data copy** (`use_data_copy`): a read inside the copy takes
      its view from `{copy}/pre_deadline/`. `copy_view` puts it there when
      the copy is made, and refuses a missing or stale view at that moment.
      A read inside the copy trusts the copy's record and opens nothing
      outside it, so the harness's every-read guards hold. Whoever makes a
      copy (the harness's perturbation and leakage checks, tests) calls
      `copy_view` (decided 2026-11-26).
    - **The loader reads the checkout's commit from its `.git` files,** never
      by starting `git`.
    - **A backtest read refuses** (raises) if the view is missing, lacks the
      gameweek, holds a row whose commit isn't before both its `deadline_utc`
      and the read's derived deadline, or was built from a different upstream
      commit than the checkout the read uses. It never falls back to the
      snapshot.
    - **A checkout that isn't a git repo** matches only a view whose record
      names no commit. The builder never writes such a record, so only test
      fixtures do (decided 2026-11-27).
    - **Live mode** never reads it.
  - **Later Premier League fixtures** appear in `fact_fixture` as **schedule
    only**: `finished` and `stats_complete` false, and results, xG and
    upstream Elo null. Fixture difficulty needs them. Their gameweek and
    kickoff come from the final folders, so a backtest knows about
    rescheduled fixtures earlier than a manager would (`docs/known_gaps.md`).
  - **Later cup and European matches are left out.** In a knockout cup a
    future tie reveals who won the earlier rounds.
- **Live mode:** the same six fact and team tables, with current status,
  news, chance of playing, price, price changes and transfers overlaid from
  the master files onto the snapshot's `dim_player`. Backtest's `dim_player`
  is the pre-deadline view, so the two modes' `dim_player` can differ in
  every column and in the players held (decided 2026-11-26).
  - **Overlay rules:** the master row with the highest `gw` wins. A cleared
    concern clears the snapshot value. A player with no master row keeps his
    snapshot values. Rows are matched by `player_id`, never by position, and
    `team_id` is not overlaid.
  - **Between a deadline and upstream's first write** of that gameweek,
    `as_of_gw` may be ahead of the newest folder with player figures; the
    loader then returns what exists. Finished cup and European matches
    already in that folder are normal, not an error.
- **As-of 0:** `fact_fixture` is the Premier League schedule with nothing
  finished, plus any cup or European match played before the GW1 deadline
  (none in either season so far), `dim_team` has no `upstream_elo`, and `dim_player` and the player
  fact tables are empty (`docs/known_gaps.md`). A live run at as-of 1 before
  upstream has written GW1 returns the same.
- **Live gameweeks:** `live_gameweeks(season, run_utc)` returns the next and
  as-of gameweeks, and `live_deadlines(season)` every gameweek's deadline,
  both from the master `gameweek_summaries.csv`.
- **Another data copy (tests and the backtest harness only):** a context
  manager in `fpl.features` under which every loader read that isn't given
  its own `root` or `cfg` takes upstream data from a given directory instead
  of the checkout named in `config/pipeline.yaml`. Code outside the loader
  never patches its private functions (decided 2026-11-14). It doesn't
  reach worker threads or processes started inside it: they read the
  checkout.
- **Next and as-of gameweek (live only):** the next gameweek is the first
  whose `deadline_time` in the master `gameweek_summaries.csv` is strictly
  after the run time. A run at the exact deadline treats it as passed. The
  as-of gameweek is the next gameweek minus 1, so it is 0 before the GW1
  deadline. After the GW38 deadline there is no next gameweek in the
  season, and the run fails with a clear error.
- **The one read outside the loader in `backtest/`:** the snapshot-timing
  audit (`backtest/snapshot_timing.py`) reads upstream's git history to find
  each snapshot's last version before its deadline. It is a check, and no
  predictor may import it (decided 2026-11-24). The outside-source Elo check
  has its own reader too ("Outside sources").
- `features.py` also holds generic features. Model-specific features live in
  the model components.
  - **Recent minutes and starts:** `recent_minutes(tables, as_of_gw,
    windows)`. For each player and each window N given by the caller, it
    returns the totals of FPL `minutes` and `starts` over the last N
    gameweeks up to `as_of_gw` in which his club had a Premier League
    fixture, plus `fixtures`, the club's fixture count in those gameweeks.
    It returns long rows: `player_id`, `window`, `minutes`, `starts` and
    `fixtures`. A double gameweek counts as one gameweek. The club is
    `fact_player_gw.team_id` for each gameweek.

## Component hand-offs

Internal to the model. Each model component exposes a function that takes
`season`, `as_of_gw` and `mode` (passed to `load_as_of`) and returns a
DataFrame, per player per fixture unless noted. Every output carries its keys:
`player_id` (or `team_id`), `match_id` and `gw`. The model-validator reads
`p_60` and `p_cs` from these for its component checks. Components return
DataFrames only; in phase 1, `export.py` writes `elo_ratings.csv` and
`fixture_difficulty.csv` from them.

| Component | Module | Depends on | Output columns |
| --- | --- | --- | --- |
| Elo | `models/elo.py` | Processed tables (results, `upstream_elo` seeds) | Per team per finished Premier League match, 2025/26 onwards, each season seeded as below: `elo_before`, `elo_after` (the `elo_ratings.csv` rows) |
| Minutes | `models/minutes.py` | Processed tables | `player_minutes`: every `dim_player` player, for each Premier League fixture of his `dim_player.team_id` club with `gw` in (`as_of_gw`, `as_of_gw` + `max_horizon`], the fixtures `elo_goals` chooses: `team_id`, `p_appear`, `p_start`, `p_60`, `exp_minutes` (decided 2026-11-23) |
| Team goals | `models/team_goals.py` | Processed tables, Elo | `team_goals(season, as_of_gw, mode)`: per team per fixture, for each team's Premier League fixtures with `gw` in (`as_of_gw`, `as_of_gw` + `max_horizon`], chosen by gameweek, not by `finished`: `team_id`, `match_id`, `gw`, `opponent_id`, `home`, `lambda_for`, `lambda_against`, `lambda_pen`, `lambda_league`, `p_cs`. `lambda_pen` is the club's expected penalty goals per match: team xG minus npxG over the goals pool's complete Premier League matches, shrunk toward the league mean by `team_goals.penalty_prior_matches` in `config/model.yaml`. `lambda_league` is the goals pool's mean goals per team-match. `p_cs` here is team-level, e^(−`lambda_against`); defence drops it before merging onto player rows, which carry their own `p_cs`. The phase 1 Elo goals model `elo_goals` returns the same rows without `lambda_pen` and `lambda_league`, and supplies `fixture_difficulty.csv` until phase 3 (decided 2026-11-25) |
| Attack | `models/attack.py` | Minutes, team goals | `attack(season, as_of_gw, mode)`: the `player_minutes` rows (same players, fixtures and keys): `team_id`, `xg`, `xa`, `xp_goals`, `xp_assists`. `xg` is expected goals in the fixture, open play plus penalties; `xa` is expected FPL assists (brief 6.3: xA mapped by the position's assists ratio), not raw xA; `xp_goals` and `xp_assists` are those × the position's points in `config/scoring.yaml`. A club-fixture's players' open-play goals add up to its λ^np, and their penalty goals to at most its `lambda_pen` (decided 2026-12-05) |
| Defence | `models/defence.py` | Minutes, team goals | `p_cs`, `exp_gc`, `xp_cs`, `xp_gc`, `xp_dc`, `xp_saves` |
| Bonus | `models/bonus.py` | Minutes, attack, defence | `xp_bonus` |
| Combine | `xp.py` | All of the above | `xp(season, as_of_gw, mode)`: every `dim_player` player whose club has a Premier League fixture with `gw` in (`as_of_gw`, `as_of_gw` + `max_horizon`], one row per fixture: `team_id`, `xp_appear`, `xp_cards`, `xp_total`. The backtest harness sums a player's rows per gameweek, and a missing player stops its run (decided 2026-11-24). Writes `projections.csv` |
| Value | `value.py` | Combine | Per player per horizon (1–5): the `player_summary.csv` columns |

- **Elo seeds** (brief data rule 12) come only from Premier League kickoff
  Elo among the finished matches in the read:
  - in 2025/26, the first season of the run, each club's first non-null
    value;
  - at the start of a later season, a club with a value at its last Premier
    League match of the previous season is re-seeded from that value (for
    2026/27, ClubElo's end-of-season 2025/26 rating, Arsenal included), and
    otherwise carries its own rating;
  - a club that didn't play the previous season (promoted, whether new to
    the run or coming back after a relegation) from its first non-null value
    in the new season, as brief data rule 12 says. A club coming back with no
    such value carries its old rating; a club new to the run with none
    raises (below).
- If a club needs a rating and has no seed in the read, the Elo component
  raises an error. That happens at 2025/26 as-of 0 and 2026/27 as-of 0-1
  (`docs/known_gaps.md`).
- Below `goals_model.min_matches` finished matches in its pool, the Elo goals
  model raises an error instead of fitting. That happens at 2025/26 as-of
  1-2.
- `team_goals` raises wherever `elo_goals` does. It also raises
  `PenaltyError` on bad penalty data (npxG above xG, or missing, on a complete
  Premier League match in its pool). That is a data error, never a read that
  raises by design (decided 2026-11-25).
- Clubs are matched across seasons on `team_code`, never `team_id` (brief
  data rule 6).
- **Last season** (the early-season blend; brief section 6, "Horizon and
  aggregation"): minutes and attack also read the season before `season`,
  joined on `player_code`. 2025/26 reads use `load_prior_season("2024-2025")`,
  so they raise `PriorSeasonError` without a current build; 2026/27 reads use
  the 2025/26 read at as-of 38, as `load_history` does. Their output columns
  are unchanged (decided 2026-12-14).
