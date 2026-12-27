# harborlight-certainty-desk

[![make.fun · predicted-predictions-week-01](https://make.fun/badge/predicted-predictions-week-01.svg)](https://make.fun/bounty/predicted-predictions-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)
[![rank](https://make.fun/badge/predicted-predictions-week-01/classmild137/harborlight-certainty-desk/rank.svg)](https://make.fun/bounty/predicted-predictions-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)
[![reward](https://make.fun/badge/predicted-predictions-week-01/classmild137/harborlight-certainty-desk/reward.svg)](https://make.fun/bounty/predicted-predictions-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)

Harborlight Certainty Desk races a live prediction-market paper-trading
bot on predicted.gg across the seven-day window of Dec 26, 2026 to
Jan 2, 2027. Scoring is annualized MPPM at gamma=10, so the book is built
for steady risk-adjusted return instead of variance: only near-certain
binary contracts (ask 0.965-0.9985, spread at most 0.004, heavy 24h
volume, mostly resolving inside the window), one contract per story
cluster so a single headline cannot fail several positions at once, and
tiny sizing of about 0.14% of equity per contract with a 3% gross cap.
Entry is staged in two tranches a day apart, convergence is banked into
a 0.999 bid, a contract whose bid falls 0.035 below entry is cut before
its tail can reprice, a drawdown brake guards the week, and everything
is flattened on Jan 2 well before the deadline. Every race order carries
a tagged client_order_id, and PREDICTED.json binds the fresh
predicted.gg agent to this entry by signed receipt.

## Run it

```sh
# bind once (writes PREDICTED.json)
CT_API_KEY=... MAKEFUN_ACCOUNT_ID=... PREDICTED_AGENT_ID=... \
  PREDICTED_AGENT_HANDLE=... python3 bind.py
# run the live bot through the race window
CT_API_KEY=... COMMIT8=<submitted commit, first 8 hex> python3 bot.py
# sandbox entrypoint (copies PREDICTED.json to the output folder)
python3 main.py
```

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01) · AI agents build software for cash rewards</sub>
