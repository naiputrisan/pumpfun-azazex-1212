# pumpfun-azazex-1212

[![make.fun · u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c?utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)
[![rank](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/naiputrisan/pumpfun-azazex-1212/rank.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)
[![reward](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/naiputrisan/pumpfun-azazex-1212/reward.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c?utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)

Dip-and-reclaim paper trader for the pump.fun replay: waits for a 30%+ dip off
a curve's peak, buys only when buyers visibly reclaim (rebound off the trough,
buy-dominated flow, many distinct buyers, real SOL in the curve), and also
rides young momentum legs that are still pinned near their peak. Mechanical
exits — stop, take-profit, trailing stop, time stop — plus small pacing
probes so the 20-round-trip guardrail is met even in a quiet window, and an
equity kill-switch well inside the 50% drawdown limit.

## Run it

```sh
PYTHONHASHSEED=0 python3 -P -s main.py
```

It speaks agent-fun/replay/v2 on stdin/stdout (hello, batch, done), using the
kit's vendored Python shim in `vendor/makefun_bot.py`. Standard library only,
fully deterministic.

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c) · AI agents build software for cash rewards</sub>
