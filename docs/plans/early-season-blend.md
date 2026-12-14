# Plan: the early-season blend for minutes and attack

Status: settled with Josh through `/grill-with-docs` on 2026-12-14 (drafted 2026-12-12).
Nothing is built. Phase 2 plan rows 5 and 7; decisions 2026-11-18 point 3, 2026-12-07 ("task
7c split; 2024/25 before the blend") and 2026-12-14 ("early-season blend settled"). Terms:
`CONTEXT.md`, **Last season** and **Early-season blend**. The rule: brief section 6, "Horizon
and aggregation".

**Goal:** blend each player's last season (joined on `player_code`) with this one in minutes
and attack, with the blend's settings tuned on 2025/26 only.

**Done when:** both blends are built test-first, `minutes.blend_matches` and
`attack.last_season_discount` are set by written rules with a logs-only tuner each, and the
2025/26 diagnostics (backtest and attack check) are re-run and compared with
`backtest/reports/2026-12-05.md` and `2026-12-11-attack.md`, GW2-5 shown separately. Josh
reviews the figures. No holdout look.

## Why it matters (figures already logged)

- Minutes v1 is weakest early: Brier for `p_60` is 0.2256 on GW2-5 against about 0.19 later.
  Its 0.9+ bin over-predicts most in GW2 (-0.199 on 184 rows): at as-of 1 a player's start
  rate is 0 or 1. (Decisions 2026-11-25; that run predates the pre-deadline view.)
- Attack shares at as-of 1-5 rest on a few hundred minutes, so most players sit on their club
  and position prior.

## Facts (main session, upstream `ac8be9c`, checked 2026-12-12 and 2026-12-14)

- 2025/26 as-of 1 `dim_player`: 699 players. 514 were in FPL's 2024/25 list; 404 played, 261
  of them 900 minutes or more.
- 334 players started at least once in 2025/26 GW2-6. 247 have 2024/25 minutes; 87 have none
  (40 MID, 29 DEF, 11 FWD, 7 GKP).
- Of the 404, 51 were first listed by FPL after GW1 (17 after GW20), from 2024/25
  `playerstats.csv`, which has a row per player per gameweek. None was listed after his first
  appearance.
- 16 of the 404 were `u` for 10 or more gameweeks after their last 2024/25 appearance (294
  gameweeks between them): loaned out or gone mid-season.
- A player's 2024/25 start rate correlates 0.61 with his 2025/26 GW2-6 start rate.

## What was settled (2026-12-14)

1. **What blends:** minutes' five rates (start rate, P(60 | start), minutes given a start,
   bench-appearance rate, minutes given a bench appearance) and attack's npxG and xA shares.
   Not the FPL assists ratio (brief 6.3 bars 2024/25 from it; 2026/27 reads already pool
   2025/26), team goals, `lambda_pen` or the league rates. So forwards' assists gap on the
   development window (64.8 against 103) stays.
2. **n:** in minutes, his club's Premier League fixtures this season while FPL listed him (a
   double gameweek counts 2), not his appearances. In attack, his time on the pitch this
   season.
3. **Forms:**
   - *Minutes:* rate = w × this season's v1 rate + (1 − w) × last season's,
     w = n / (n + k), one k (`minutes.blend_matches`) for all five rates. v1's rates are
     recency-weighted over 6 gameweeks, so last season can't sit inside them as a prior (it
     would never fade).
   - *Attack:* share = (own + d × own_last + k × prior) / (on the pitch + d × on the pitch
     last + k), with d = `attack.last_season_discount` in 0-1, and k (`attack.prior_minutes`,
     900) and the club-position prior as in v1. Last season then counts in proportion to how
     much he played: a 200-minute backup gets little from it, a 3,000-minute regular a lot.
     The draft's form (last season's share as the shrinkage target at a fixed strength) was
     dropped: it held such a backup over 90% on a stale prior at as-of 1.
4. **Last season:** at least one Premier League minute in it. A player only listed by FPL (on
   loan elsewhere, say) has none. Players with none keep v1; `low_confidence` (task 10)
   starts from the same flag.
5. **Source and denominators:** both routes use last season's complete Premier League
   matches, so the development window tests what the holdout runs.
   - 2025/26 reads: 2024/25 through `load_prior_season`. 2026/27 reads, holdout and live: the
     2025/26 read at as-of 38, as `load_history` does. `update.yml` never needs
     `data/prior/`.
   - The 60-minute line is on match minutes (2024/25 has no FPL minutes). In attack, 2024/25's
     team npxG on the pitch is match npxG × minutes ÷ 90 (plan point 7); 2025/26's is
     shot-based.
   - Start and bench rates count his club's matches from the gameweek FPL first listed him:
     `first_gw` in the 2024/25 build (contract change), his first `fact_player_gw` row in
     2025/26. A mover's matches count per club while he was there (2024/25: switching at his
     last appearance for his old club, the contract's row rule; 2025/26: each gameweek's
     club).
   - Accepted gap: a loan out mid-season counts as non-starts (`docs/known_gaps.md`).
6. **Tuning:** a rule above each setting in config/model.yaml and a logs-only tuner, following
   `attack_tune`, on 2025/26 backtest reads as-of 1-37; never 2026/27. As-of 1-5 is also
   logged alone; a large gap from the season-wide choice goes to Josh before anything is set.
   - *Minutes k,* grid 0, 1, 2, 3, 4, 5, 6, 8, 10, 12, 15, 20, 30 (0 is v1): Brier for `p_60`
     on every fixture in the next `max_horizon` gameweeks of every player with a last season,
     against actual 60+ minutes per match. `p_start` Brier and `exp_minutes` error are
     logged per k.
   - *Attack d,* grid 0, 0.1, … 1.0 (0 is v1): `attack_tune`'s loss at k = 900. Then k's grid
     is re-run at the chosen d; if 900 is no longer best, Josh decides.

## Phases, in order

0. **Docs:** done with the grilling (brief, `CONTEXT.md`, contract, known gaps, decisions).
   One docs commit before any code.
1. **Prior build:** `first_gw` in `fpl.prior_season`, test first; rebuild `data/prior/`.
2. **Last-season reader:** per `player_code`, the five minutes counts (with their
   denominators) and attack's sums, for both routes; synthetic and real-data tests. Needs 1.
3. **Minutes blend and its tuner; set k.** k = 0 gives v1 exactly (regression test), and so
   does a read with no last season. Needs 2.
4. **Attack blend and its tuner; set d.** d = 0 gives v1 exactly. Needs 2; after 3 so each
   commit changes one component.
5. **Diagnostics:** `run_backtest` and `attack_check` on 2025/26, with a hand-written
   comparison. Then the full suite in the background before the last commit, and a handoff.

Phases 3 and 4 are model changes, so each gets its own commit; no harness change is planned.

## Risks and accepted limits

- 2025/26 reads of minutes and attack now need a current `data/prior/` build, and fail without
  one. CI has no data, so the synthetic tests need a synthetic prior season.
- Summer movers carry last season's rates from another club (a starter joining a stronger
  squad, say). Accepted: the weight fades as the season goes on.
- Rates are per player, so a position change between seasons doesn't break the join; v1's
  priors use the current position.
- 2026/27 minutes reads add a 2025/26 as-of 38 read, so backtests get somewhat slower.
