# FPL xP Model

Predicts each Premier League player's expected FPL points (xP) for each of the next five gameweeks, and turns them into value rankings, transfer suggestions and an optimal squad over a horizon the user chooses, shown in an Excel workbook.

## Language

### Gameweeks and time

**Gameweek**:
One FPL scoring round, numbered 1-38, in which a team may play zero, one or two fixtures.
_Avoid_: round, matchweek

**Deadline**:
The time after which transfers, captain picks and team changes no longer count for a gameweek: 90 minutes before its first kickoff.
_Avoid_: lock, cutoff

**Fixture**:
A Premier League match in the FPL schedule; it belongs to exactly one gameweek, which can change if it is rescheduled.
_Avoid_: game, tie

**Match**:
Any competitive game a team plays, in any competition. Only the Premier League ones are fixtures. A cup or European match belongs to the gameweek whose deadline most recently passed before kickoff, whatever folder upstream files it in.
_Avoid_: fixture (for cup or European games)

**Complete match**:
A finished match whose team xG and player rows (for each of its Premier League clubs) are present. Only complete matches supply xG and player match stats; Elo results come from every finished match. Upstream's "processed" flags are not used: they stay false on complete matches.
_Avoid_: processed match, completed match, played match

**On-pitch spell**:
The stretch of a match a player spent on the pitch, on the match clock: from kickoff or the minute he came on, to the minute he went off, was sent off, or the final whistle. An unused substitute has none. The attack measures a player's share of his team's xG during his spells.
_Avoid_: stint, appearance (FPL's term for playing at least one minute)

**Blank gameweek**:
A gameweek in which a team has no fixture, so its players score 0.
_Avoid_: blank week, free week

**Double gameweek**:
A gameweek in which a team has two fixtures; a player's xP is the sum over both.
_Avoid_: DGW (in prose), double week

**Next gameweek**:
The first gameweek whose deadline is after the run time, and the first gameweek of every horizon.
_Avoid_: current gameweek, upcoming gameweek, target week

**Horizon**:
The number of gameweeks, starting at the next gameweek, that xP is summed over: 1 to 5, chosen by the user for the whole workbook, default 5. Exactly one horizon is in force at a time; every xP total, value ranking, squad and transfer check uses it.
_Avoid_: window, lookahead, planning period

**As-of gameweek**:
The gameweek before the next gameweek: the latest gameweek whose data a run may use, possibly only part-played. A run also sees cup and European matches that kicked off before the GW g+1 deadline, never later ones.
_Avoid_: current gameweek, latest gameweek

**Pre-deadline view**:
Each player's whole record for a gameweek (club, position, status, chance of playing, news, price, ownership, set-piece orders and **ep_next**), as upstream's master player files held it at their last commit before that gameweek's **deadline**. The backtest's players come from it, for GW2-38 (decided 2026-11-25).
_Avoid_: deadline snapshot, live read

### Points

**xP**:
The model's expected FPL points for a player in one gameweek, summed over that gameweek's fixtures; 0 in a blank gameweek.
_Avoid_: projected points, EP

**Horizon xP**:
The plain, unweighted sum of a player's xP over the gameweeks in the horizon (no decay; decided 2026-11-09).
_Avoid_: weighted xP, decayed xP, total xP

**ep_next**:
FPL's own expected points for a player in the next gameweek; the benchmark the model must beat.
_Avoid_: EP, FPL xP

**Fixture difficulty**:
A team's expected goals for (`lambda_for`), expected goals against (`lambda_against`) and clean-sheet probability (`p_cs`) in one fixture. A gameweek's or horizon's difficulty is the plain sum over its fixtures.
_Avoid_: FDR (FPL's own 1-5 rating), fixture rating

### Team strength

The method for the outside-source Elo check is in `docs/decisions.md`, "2026-11-17: main - outside-source Elo check method settled".

**Elo rating**:
The model's own strength rating for a club, updated after every Premier League result from 2025/26 GW1 on. Each season starts from upstream Elo where there is one (2025/26 from each club's GW1 value; 2026/27 from ClubElo's end-of-season 2025/26 rating, promoted clubs from their 2026/27 GW1-2 value). A club with no upstream value carries its own rating forward. The gap between two clubs' ratings, plus home advantage, gives each side's **fixture difficulty**.
_Avoid_: ClubElo, strength, Elo (unqualified)

**Upstream Elo**:
ClubElo's rating at kickoff, as published by upstream. Only some gameweeks hold a genuine before-match value (see `docs/data_contract.md`). Used for seeds and, where genuine, as the target the Elo rating is tuned and checked against.
_Avoid_: Elo (unqualified), ClubElo rating

**beyondELO rating**:
beyondELO's club rating before and after each Premier League match, pulled through its API (`ext_beyondelo`). An outside check, never a seed or a model input.
_Avoid_: outside Elo, BE rating, Elo (unqualified)

**Outside-source Elo check**:
Josh's comparison of the **Elo rating** with the **beyondELO rating** on the matches where **Upstream Elo** can't serve as a check. **Predictive log-loss** decides it; **ranking agreement** is a diagnostic with no pass mark. Figures without **promoted club** matches are reported alongside, with no verdict of their own.
_Avoid_: beyondELO comparison, Elo comparison

**Promoted club**:
A club in a season's Premier League that wasn't in the previous season's. beyondELO doesn't rate the Championship, so its rating starts from the club's last Premier League spell.
_Avoid_: new club, newly promoted team

**Predictive log-loss**:
How well a rating's before-match gap predicts the result (home win, draw, away win), from an ordered logistic fit per source. Numerator: the sum of −ln(probability given to the actual result) over scored matches. Denominator: the number of scored matches. Unit: nats per match; lower is better. Fitted on 2025/26 GW1-26; scored on 2025/26 GW27-38 and 2026/27 from GW3, reported per window and pooled; the verdict uses the pooled figure. The no-skill baseline is the same fit with no gap.
_Avoid_: log-loss (unqualified), accuracy

**Ranking agreement**:
Spearman's rank correlation between the **Elo rating** and the **beyondELO rating** before kickoff, over one gameweek's team-kickoffs. No unit, from −1 to 1. Reported per gameweek with each window's median and minimum. A diagnostic only.
_Avoid_: correlation (unqualified), rating agreement

**Poor Elo rating**:
The **outside-source Elo check**'s fail verdict on the pooled windows: either our mean per-match log-loss difference from beyondELO's is above zero by more than two standard errors, or our log-loss isn't below the no-skill baseline's. The Elo component is then rebuilt before phase 2's Dixon-Coles work starts.
_Avoid_: bad Elo, Elo fail

**Own-goal rate**:
League own goals ÷ league goals, from the same point-in-time read as the team goals pool. A club's expected goals include own goals in its favour, which no player is credited with, so the attack removes this share before splitting a club's non-penalty goals among its players. One league-wide rate, never per club.
_Avoid_: OG share (unqualified)

**Development window**:
2025/26 in full. The model is tuned and iterated against it freely, and the backtest's diagnostics on it carry no pass mark. In phase 2, only the holdout (2026/27 to date) decides the acceptance gate.
_Avoid_: training set, dev set

**Holdout look**:
Any scoring of the model or a component on 2026/27 to date. Each is approved by Josh and logged in `docs/decisions.md` before it runs; its 2026/27 figures go to Josh, and nothing the look scored changes afterwards without his call, logged in `docs/decisions.md` (since 2026-12-07 the main session both builds and scores). The **outside-source Elo check**'s 2026/27 window is the third look; it runs again only after a **poor Elo rating** and a rebuild.
_Avoid_: test-set peek, validation run

### Player model

**Last season**:
The season before the one being read, joined on `player_code`: 2024/25 for 2025/26 reads (the prior-season build, player priors only) and 2025/26 for 2026/27 reads. Only its complete Premier League matches count. A player has a last season if he played at least one minute in them; a player only listed by FPL, such as one on loan elsewhere all season, has none. His rates' denominators count his club's matches from the gameweek FPL first listed him (decided 2026-12-14).
_Avoid_: prior season (the build's name, not the player's), previous year

**Early-season blend**:
How a player's last season informs this season's minutes and attack, fading as this season's evidence grows. Minutes: each of its five rates is w × this season's rate + (1 − w) × last season's, w = n ÷ (n + k), where n is his club's Premier League fixtures this season while FPL listed him (a double gameweek counts 2). Attack: last season's npxG, xA and team figures on the pitch count at a discount d alongside this season's, before the shrinkage toward the club-position prior, so last season weighs in proportion to the time he played. It never feeds the FPL assists ratio, team goals or the league rates. A player with no last season is unaffected (decided 2026-12-14).
_Avoid_: prior-season blend, carry-over

### Player metrics (`players.csv`)

Unless stated, every metric covers **season to date**: the current season's finished Premier League fixtures up to the as-of gameweek. Per-match stats (xG, xA) use complete matches only.

**Appearance**: a fixture in which the player played at least one minute.

**Minutes, starts, total points**: season-to-date totals from FPL's own per-gameweek figures.

**PPG**: total points ÷ appearances, matching FPL's own figure.

**xG90 / xA90**: Σ xG (or xA) ÷ Σ minutes × 90, using the model's match-data xG and xA, not FPL's `expected_goals`, except in match rows filled from FPL because upstream has none (brief data rule 17). Minutes are `minutes_played` in the same complete matches as the xG, so a match whose xG isn't loaded counts in neither. 0 when minutes are 0.

**DC90**: Σ FPL defensive-contribution count ÷ Σ minutes × 90. The count is CBIT for defenders and CBIRT for midfielders and forwards; goalkeepers are always 0. 0 when minutes are 0.

**Penalty taker**: true when the player is first on FPL's penalty order.

**Net transfers (GW)**: FPL transfers in minus out since the last deadline, in managers.

**Price change (GW / start)**: FPL price change since the last deadline, or since the season started, in £m to one decimal.

### Operations

**Upstream refresh**:
A new commit to the FPL-Core-Insights data repo; about three a day, at drifting times.
_Avoid_: upstream update, data drop

**Run**:
One scheduled pass of the update pipeline, every 3 hours at 23 minutes past (00:23 to 21:23 UTC; GitHub may start it late or drop it). It publishes the newest **upstream refresh** that existed when it started, only if it is new and every validation passes; otherwise nothing.
_Avoid_: job, build, refresh (in Excel, "refresh" means reloading the CSVs)

**Data age**:
The time since the run that produced the workbook's data: now minus `meta.run_utc`, in hours. Flagged red above 24.
_Avoid_: freshness, staleness

## Relationships

- Each **Gameweek** has one **Deadline**, and the **As-of gameweek** is always the **Next gameweek** minus one.
- Each **Fixture** has two **Fixture difficulties**, one per team.
- Only the finished matches of the **As-of gameweek** feed a run. A player's gameweek figures count once all their club's fixtures in it are finished, and their match stats once each match is a **Complete match**.

## Flagged ambiguities

- "Current gameweek" (FPL's `is_current`, `meta.current_gw`) means the **as-of gameweek**, not the gameweek being predicted. Upstream's `is_current` and `is_next` flags are not used to find the **next gameweek**: they update only when upstream refreshes, hours after a deadline.
- "Elo check" has two meanings: the **Elo component check** (task 4, brief section 7; tests the Elo rating against ClubElo and results, with pass marks) and the **outside-source Elo check**. Name the one you mean. Bare "Elo" is also ambiguous: say **Elo rating** for ours and **Upstream Elo** for ClubElo's. FPL's team "strength" ratings are a third, unrelated measure.
- The processed table `fact_fixture` holds **matches** from every competition, despite its name; only its Premier League rows are **fixtures**.
- "Time decay" in the Dixon-Coles team-goals fit down-weights *past* matches when fitting, and stays. It is unrelated to the (absent) decay across a **horizon**.
- "Snapshot" means a gameweek folder's files as they stand today, which upstream may have rewritten after the next deadline. Player fields known before a deadline are the **pre-deadline view**, not a snapshot. In 2025/26 GW2-3 the two differ even at the same commit, because upstream had already started the next gameweek's master rows.
