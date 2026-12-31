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
