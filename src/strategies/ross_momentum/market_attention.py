"""Parallel scanner view for research. Never changes the selected list."""

from collections import Counter


class Attention:
    def __init__(self):
        self.at = None
        self.rows = []
        self.counts = Counter()
        self.replacements = Counter()

    def add(self, row):
        if self.at != row["time_utc"]:
            self.flush()
            self.at = row["time_utc"]
        self.rows.append(
            (
                int(row["rank"]),
                row["symbol"],
                row["con_id"],
                row["state"] == "LIVE",
                row["market_data_type"] == "1"
                and not row["broker_error"]
                and row["feed_conflict"] in ("", "False"),
            )
        )

    def flush(self):
        if not self.rows:
            return
        rows, self.rows = sorted(self.rows), []
        if (
            [r[0] for r in rows] != list(range(1, 51))
            or len({r[2].lstrip("0") for r in rows}) != 50
            or any(not r[1] or not r[2].isascii() or not r[2].isdigit() or int(r[2]) <= 0 for r in rows)
        ):
            self.counts["incomplete"] += 1
            return
        if not all(r[4] for r in rows):
            self.counts["feed_uncertain"] += 1
            return
        active = [r for r in rows if r[3]]
        self.counts["complete"] += 1
        self.counts["live_rows"] += len(active)
        self.counts["no_live_rows"] += int(not active)
        self.counts["under_five_live"] += int(len(active) < 5)
        self.counts["no_live_focus_with_active_peers"] += int(bool(active) and active[0][0] > 5)
        for rank, symbol, cid, *_ in active[:5]:
            if rank > 5:
                self.replacements[symbol + "#" + cid] += 1

    def report(self):
        self.flush()
        return dict(
            execution_allowed=False,
            snapshots=dict(self.counts),
            alternate_attention_rows=dict(self.replacements),
        )
