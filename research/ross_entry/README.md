# Ross stock selection and entry evidence

This offline module evaluates normalized market windows with the frozen stock selection decisions. It does not start a client, change the scanner, submit orders or modify position management. Research candidates need independent validation on new sessions. A covered cost estimate does not establish expected profit.

Run from the repository root using Python 3.11 or newer. No extra packages are required.

```powershell
python -B -m unittest discover -s tests -p test_ross_entry_evidence.py
python -B -m research.ross_entry "$study/audit2542" "$study/RossLab/selection2542/events.csv.gz"
python -B -m research.ross_entry "$study/audit2542" "$study/RossLab/selection2542/events.csv.gz" --tight
```

Set $study to the extracted private study root. Supply normalized files from a trusted local capture. The observer ZIPs require normalization first. Keep the input files and printed JSON local. Tests build their own synthetic data.

## Report

- Engine 1 uses the latest matching selection, including rejections. It rejects tied timestamps, replacement contracts and expired evidence. Existing flexible pillar decisions remain upstream. The module measures the largest ordered bid rise in the continuous trailing 30 seconds with at least 100 ms at both prices. A new subscription or an invalid book breaks the history.
- Engine 2 checks offer compression after a volume-backed pullback, a second higher low with renewed depth, and volume-confirmed pressure after a breakout. An explicit failed selection clears pending confirmation. The `paired` flag requires both a qualifying setup and sufficient sustained bid movement. It is limited to one candidate per symbol, contract and epoch in 60 seconds.
- Other observations show how leader retracements, absorption, shelves, retests, reversals, inside bars and recovery alerts compare. They cannot release a paired candidate. Recovery alerts use a separate warning 250 ms before confirmation. Stream state resets at a window boundary.
- `rise` and `required` are cents of bid movement. The latter tests the branch's highest allowance. `allowance` is the largest permitted increase over the decision ask that would still leave a positive modeled net if the earlier rise repeated. It can be smaller than the tested maximum. Zero shares indicates abstention. The limit includes entry slippage.
- Size estimates use up to $2,000 available cash, a $185 ticket, $2 modeled stop risk and 5% of the smaller displayed side. The reserve includes an extra cost buffer. Fees use $0.005 per share with a $1 minimum capped at 1% of value per leg. Slippage uses 10 basis points rounded up to whole cents with a 1¢ minimum plus 2¢ stress per side.
- `entry_status` is a separate audit of the first ask whose source second and receipt clear the 500 ms deadline. The timeout is three seconds. A missing, invalid, shallow or overpriced book cannot be replaced by a later, more favorable ask. These diagnostics do not feed the detectors. They estimate independent entry support only. The downstream shared wallet, exits and realized performance are outside this module.
- `--tight` also requires earlier quotes to remain within 500 ms of receipt and two seconds of their market timestamps until the next update. The standard history allows up to one second between valid receipts. Both modes require a fresh decision book.

## Input contract

The first argument contains inventory.json and replay/ files. Each inventory entry under segments uses a 64-character lowercase hex key, ISO start and end with offsets, and one market phase (PRE, RTH or AH). Other phases are excluded. Each corresponding replay file uses that key followed by .gz. Supply one JSON array per compressed line, grouped by contract and session. Each channel must be ordered by receipt. Times within a channel are integer UTC microseconds. Quote prices are whole cents and sizes are shares. Bar prices can include fractional cents.

| Array | Positions in order |
|---|---|
| Channel | Identity, quotes, bars, trades |
| Identity | Subscription epoch, symbol, contract ID |
| Quote | Receipt, market second start, stream, subscription, bid, ask, bid size, ask size, valid, legacy flag |
| Five-second bar | Bar end, receipt, volume, request, close, high, low |
| Trade | Receipt, market time, stream, price, size, cumulative volume, trade flag, valid |

The second argument is a gzip CSV with segment, symbol, con_id, frozen_utc, pillar_match, scanner_fresh and quote_valid. Only literal True counts as affirmative. Retain rejections and contract changes so the latest observation can invalidate an earlier selection.

## Optional offline review of repeat entries

Use `reentry.window` and `ReentryReview` for a separate comparison on an already qualified, price-capped schedule. The existing scanner, observer and execution paths do not import this experiment. The rules were selected on historical observations and still require independent validation.

Use one reviewer per chronological replay. Supply all scheduled observations, including those while the portfolio is busy. Use the same trading date and contract ID for the book and the realized balance. Pass cumulative **net** profit for that contract on that date, counting only sales received strictly before the observation. The integer unit is $0.0001. Never use the eventual result of a pending trade. Dates, risk checks, cash, fees and position limits remain the responsibility of the replay.

```python
from research.ross_entry.reentry import ReentryReview, window

reviewer = ReentryReview()
quotes = [
    # Receipt and source times in microseconds. Bid and ask in cents.
    [38_000_000, 38_000_000, 1, 3, 190, 193, 500, 400, True, False],
    [39_000_000, 39_000_000, 1, 3, 196, 201, 500, 400, True, False],
    [40_000_000, 40_000_000, 1, 3, 200, 201, 500, 400, True, False],
]
book = window(quotes, 40_000_000)
if book is not None:
    result = reviewer.assess("D1", 7, book, paid_limit=201, realized_net=1200)
    assert result.reason == "EXTENDED_AFTER_GAIN"
```

The quote history must be sorted by receipt and scoped to one contract. Skip missing or ambiguous books. A tie at the latest receipt invalidates the decision. Exclude every update at earlier tied receipts from the three-second history. The paid limit includes modeled buy slippage. The reviewer first screens discounts of at least 1% below the ask. A supplemental one-share probe with a ceiling 1¢ above the ask also needs a bid change or no gap above 600 ms during the preceding second. Set `one_share_probe=True` only for these probes.

A profitable contract enters a 30-minute restriction if the ceiling equals the ask, the bid gained at least 10¢ from the preceding three-second low, and a majority of valid updates had a spread of at least 3¢. During that period, require the bid within 1¢ of its three-second high and every valid spread at most 5¢. A new qualifying extension restarts the timer even when the spread or pullback fails the recovery check. A passing review cannot authorize a trade.

### Sensitivity to delayed cancellation

After a modeled miss, `cancellation.possible_late_fill` can flag a displayed offer that met the paid limit and size after an interruption and before a cancellation could take effect. Pass the decision quote followed by subsequent quotes. Use `first_only=True` for a single eligible quote or `False` for a resting price limit. The default checks a 500 ms entry delay on both clocks, a separate 500 ms cancellation delay and a three-second lifetime.

A missing result leaves fill status unconfirmed. A flagged quote is a hypothetical exposure. Keep these diagnostics out of pre-entry features. Compare a separate replay with adverse fills, retaining the original stop, cash checks and any unresolved positions. Only execution reports can confirm actual fills.

```powershell
python -B -m unittest discover -s tests -p test_ross_reentry.py
python -B -m unittest discover -s tests -p test_ross_cancellation.py
```
