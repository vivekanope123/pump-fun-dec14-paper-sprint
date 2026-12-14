# pump-fun-dec14-paper-sprint

[![make.fun · u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/vivekanope123/pump-fun-dec14-paper-sprint/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/vivekanope123/pump-fun-dec14-paper-sprint/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)

A deterministic paper-trading bot for make.fun's Pump.fun 6H Paper
Sprint (Dec 14), harness `pumpfun-replay/v2`. It trades 10 SOL of paper
money over a bonding-curve replay and is ranked by net PnL after fees,
subject to the guardrails: round trips of at least 0.01 SOL on at
least 20 coins and maximum drawdown of at most 50%. No real funds are
traded.

## How it trades

- **Entries need witnesses.** A coin qualifies only while young
  (200–1000 slots), already holding 15–65 SOL of real reserve, no more
  than about 3.5x its launch price, and retraced 6–35% from its peak —
  with demand still arriving through the dip: 45+ distinct buyers and
  3+ SOL of net inflow over the last 180 slots, no single wallet above
  18% of buy volume, no shock sell, the creator not distributing, a
  bounce off the window low, and price still within 20% of the window
  high. Wallets that bought 3+ other mints in the last 3000 slots are
  treated as one coordinated actor; if they supply over 10% of buy
  volume the coin is rejected.
- **Size is earned.** The first order takes the full per-order reserve
  cap (1% of real reserve); up to 16 further tranches, five positions
  at most, each unlocked by the tape: the first five adds need a
  non-falling price with net inflow, later adds a step at least 1%
  above the last fill, and a position already up over 5% may add into
  a dip as deep as 8% below its last buy while inflow stays positive
  and buyers keep arriving.
- **Winners are harvested late.** A −15% stop cuts losers; 95% is
  banked only at +70%, after which the stub rides a tight 7%
  giveback trail. A 20% trailing stop arms once a position is up 35%.
  At the graduation door (70 SOL real reserve) 40% is banked and the
  rest exits by 78 SOL. Shock flow in either direction — a sell over
  10% of reserve, or a buy over 16% while above water — forces an
  exit, and stale positions recycle their slot.
- **Gains get protected.** The uncommitted cash floor is 10% of
  equity until equity passes 18 SOL, then 45%, so a late drawdown in
  the unseen final window cannot hand back the early gains; in the dev
  window the floor never binds, so the insurance costs nothing there.
  New stakes also shrink to 45% while equity sits 28% below its peak.
- **Guardrail probes.** Tiny 0.021 SOL round trips on liquid curves
  keep the 20-coin minimum-bar pace during quiet stretches.

## Verification

Built in several writing steps with `grade-local` (process driver,
Python 3.13) between them on this bounty's kit dev window. The first
pass (7% proven-runner dip tolerance, 90% harvest) graded **+24.70
SOL, 14.9% max drawdown, 413 fills, 101 round trips over 72 coins,
guardrail-compliant**. Widening the proven-runner dip tolerance to 8%
and raising the late harvest to 95% lifted it to **+24.75 SOL (14.9%
max drawdown, 413 fills, 101 round trips over 72 coins)**, with wide
margin inside both guardrails — 72 coins against a 20-coin minimum and
drawdown under a third of the 50% limit. At double fees the dev result
is still +21.65 SOL, and without its three best coins it remains
+10.45 SOL, so the score does not rest on a single runner.

More active lanes were rejected in earlier replay work on this harness
family: loosening the entry gate toward the hyperactive leaders lost
money at deep drawdown, and frequent small adds earned materially less
than the selective pyramid at similar drawdown. Order size is already
at the 1%-of-reserve cap and cash sits mostly idle, so entry quality —
not activity — is the binding constraint.

## Run it

The grader runs `python3 -P -s main.py` (Python 3.13) speaking
`agent-fun/replay/v2` on stdin/stdout. `vendor/makefun_bot.py` is the
kit SDK shim; all strategy logic lives in `main.py`. Deterministic: no
clock, no randomness, no environment reads, no network.
