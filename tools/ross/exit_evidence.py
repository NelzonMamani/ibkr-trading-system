"""Offline checks on collector exports. No fills or policy rankings inferred."""
from collections import Counter, defaultdict
from csv import DictReader
from decimal import Decimal
from io import TextIOWrapper


class ExitEvidence:
    def __init__(self):
        self.trades = {}
        self.events = defaultdict(dict)
        self.files = Counter()

    def read(self, archive):
        for name in ("engine3_management.csv", "independent_focus_sim.csv"):
            if name in archive.namelist():
                with TextIOWrapper(archive.open(name), encoding="utf-8-sig") as stream:
                    self.add(name, DictReader(stream))

    def add(self, name, rows):
        self.files[name] += 1
        for r in rows:
            if r["symbol"] in ("SPY", "QQQ"):
                continue
            if name == "engine3_management.csv":
                if r["experiment"] != "E3_DIRECT_SIM" or r["state"] != "FLAT":
                    continue
                key = r["con_id"], r.get("entry_utc") or r["entry_uk"]
                if not all(key):
                    raise ValueError("missing SIM identity")
                group = self.trades
            elif name == "independent_focus_sim.csv":
                if r["research_only"] != "True" or not r["event_id"]:
                    raise ValueError("invalid focus identity")
                key = r["policy"]
                group = self.events[r["symbol"], r["event_id"]]
            else:
                raise ValueError("unknown export")
            if group.setdefault(key, r) != r:
                raise ValueError("conflicting exit evidence")

    def report(self):
        outcomes, stops = Counter(), defaultdict(Counter)
        for row in self.trades.values():
            reason = row["exit_reason"]
            outcomes[reason] += 1
            if reason not in ("SAMPLED_STOP", "TRAILING_STOP"):
                continue
            gap = row.get("exit_observation_gap_s")
            lane = "UNKNOWN"
            if gap:
                seconds = Decimal(gap)
                if not seconds.is_finite() or seconds < 0:
                    raise ValueError("invalid exit gap")
                lane = "OVER_2S" if seconds > 2 else "WITHIN_2S"
            # Earlier exports can lack the price evidence independently of timing.
            if any(row.get(k) in (None, "") for k in ("exit_stop_cents", "bid_cents")):
                stops[lane].update(stops=1, unknown_shortfall=1)
                continue
            short = max(0, int(row["exit_stop_cents"]) - int(row["bid_cents"]))
            if "stop_shortfall_cents" not in row:
                stops[lane].update(derived_shortfall=1)
            elif short != int(row["stop_shortfall_cents"] or 0):
                raise ValueError("stop shortfall mismatch")
            stops[lane].update(stops=1, below_stop=int(short > 0), shortfall_cents=short)
        focus = Counter()
        for group in self.events.values():
            if set(group) == {"NONE"}:
                focus["no_policy"] += 1
            elif set(group) != {"FIXED_2R", "BREAKEVEN_2R", "TRAIL_1R"}:
                focus["incomplete"] += 1
            elif any(r["state"] == "GAPPED" for r in group.values()):
                focus["gapped"] += 1
            else:
                focus["other"] += 1
        return dict(execution_allowed=False, files=dict(self.files), closed_direct=len(self.trades),
                    exit_reasons=dict(outcomes), stops_by_exit_gap={k:dict(v) for k,v in stops.items()},
                    unique_focus_events=len(self.events), focus_groups=dict(focus))
