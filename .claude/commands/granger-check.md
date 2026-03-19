```markdown
# Granger Gate Check

Before generating any code or recommendations that involve:
- Docker or docker-compose
- PostgreSQL, MongoDB, or any database
- Streamlit, FastAPI, or any dashboard/API layer
- XGBoost, scikit-learn, or any ML model beyond statsmodels
- Polygon.io, Alpaca, or any paid data vendor
- Any live signal, execution, or trading logic
- Any Phase 1, 2, 3, or 4 deliverable

You MUST first run this checklist and stop if any item fails.

## Checklist

1. Has the Granger causality test been run in senticast_poc.ipynb Step 7?
2. Is the p-value < 0.05 confirmed at lags 15m, 1h, AND 4h?
3. Has this passed on >= 2 tickers (GM + F or GM + STLA)?
4. Is the PASS verdict printed in the Summary cell of the notebook?
5. Does the outputs/ folder contain cross_correlation.png?
6. Does data/features/s_surprise.csv exist with a computed baseline?

## If Any Item Above is NO

- Do NOT generate Phase 1+ code.
- Print this message exactly:

  "Granger Gate is not cleared. Phase 1 work cannot begin until
  p < 0.05 is confirmed on >= 2 tickers at >= 2 lags and the
  PASS verdict is printed in the notebook Summary cell.
  Return to senticast_poc.ipynb and complete Phase 0 first."

- Then suggest which Phase 0 step is likely incomplete based on
  which checklist items failed.

## If All Items Are YES

- Confirm graduation: "Granger Gate CLEARED. G1 graduation
  conditions met. You may proceed to Phase 1 planning."
- Remind the user that yfinance must be replaced with Polygon.io
  or Alpaca as the first action at Phase 1.
- Remind the user that GDELT free tier must be replaced with a
  paid real-time news feed at Phase 1.
- Do not write any Phase 1 infrastructure code until the user
  explicitly confirms they are ready to begin Phase 1.
```
