"""Offline build check for a freshly generated, trusted MDC bundle only."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace


def check(app):
    # Do not start main, a broker connection, subprocess or actual display capture.
    def offline(event, args):
        if event.startswith("socket.") or event in ("subprocess.Popen", "os.system"):
            raise PermissionError("offline volume verification")

    sys.addaudithook(offline)
    sys.path.insert(0, str(app.parent / "FocusBars.zip"))
    g = runpy.run_path(str(app))
    from src.strategies.ross_momentum.observation_selection import select

    at = datetime(2026, 12, 21, 15, tzinfo=timezone.utc)
    days = g["prior_sessions"](at.date())
    def clock(seconds):
        return (at + timedelta(seconds=seconds)).isoformat()

    g["collect_calibrations"].__globals__["now"] = lambda: at + timedelta(seconds=1)
    identity = dict(symbol="XYZ", con_id=42)
    epoch = int(at.timestamp() - 10) * 10**9

    def quote(s, value="1000000"):
        q = dict(identity, request_id=21, rank=1, requested_utc=clock(-2), last=5,
                 last_received_utc=clock(s), market_data_type=1, market_data_type_received_utc=clock(-2),
                 last_trade_epoch=int(at.timestamp()) + s, last_trade_epoch_received_utc=clock(s),
                 raw_volume=value, raw_volume_received_utc=clock(s), frozen_utc=clock(s))
        return dict(first_complete=q, primary_exchange="NASDAQ", security_type="STK", currency="USD")

    def run(case):
        meta = dict(status="SAMPLED", server_version=190, connection_epoch=epoch,
                    calibrations={}, float_receipts=[], capture_start_utc=clock(-5))
        items = [dict(date=d, ohlc=[4]*4, volume="200000", received_utc=clock(.4)) for d in days]
        if case == "fraction":
            items[-1]["volume"] = "200000.125"
        if case == "short":
            items.pop()
        if case == "duplicate":
            items.append(items[-1].copy())
        if case == "below":
            items[-1]["volume"] = "200001"
        daily = dict(identity, kind="daily", state="COMPLETE", duration="35 D", request_id=45,
                     requested_utc=clock(-1), ended_utc=clock(.5), bar_size="1 day", format_date=1,
                     use_rth=0 if case == "wrong_session" else 1, what="TRADES", items=items)
        if case == "late_callback":
            daily["items"][0]["received_utc"] = clock(.6)
        if case == "old_history":
            daily["connection_epoch"] = epoch - 1
        if case == "wrong_basis":
            daily["what"] = "MIDPOINT"
        history = ("XYZ", days[0], 200001 if case == "wrong_daily" else 200000)
        watch = {"XYZ": 1000001 if case == "wrong_live" else 1000000}
        frames = [(at + timedelta(seconds=s), watch, history) for s in (0, .25)]
        display = SimpleNamespace(state="READING", build="10.50",
                                  snapshot=lambda: [] if case == "no_display" else frames)
        g["collect_calibrations"](meta, [quote(0)], [daily], display)
        if case in ("wrong_live", "wrong_daily", "wrong_session", "duplicate", "no_display",
                    "late_callback", "wrong_basis", "old_history") and meta["calibrations"]:
            raise ValueError(f"unexpected calibration for {case}")
        if case == "reconnect":
            meta["connection_epoch"] += 1
        sample = quote(0 if case == "early" else 2, "0" if case == "zero" else "1000000")
        q = sample["first_complete"]
        if case == "wrong_contract":
            q["con_id"] += 1
        if case == "wrong_exchange":
            sample["primary_exchange"] = "NYSE"
        if case == "fractional_live":
            q["raw_volume"] = "1000000.1"
        if case == "wrong_server":
            meta["server_version"] += 1
        if case == "stale":
            q["raw_volume_received_utc"] = clock(-1)
        ctx = [] if case == "no_daily" else [daily]
        evidence, = g["evidence_rows"]([sample], ctx, meta, at)
        e = json.loads(evidence)
        if (e.get("volume") is not None) != (e["volume_status"] == "TWS_CALIBRATED"):
            raise ValueError(f"ambiguous calibrated volume for {case}")
        result = select(q, e, ctx, days[0], datetime.fromisoformat(q["frozen_utc"]))
        if e["execution_allowed"] is not False or result["state"] == "SELECTED":
            raise ValueError("synthetic study promoted")
        return (e.get("volume"), result["pillars"]["volume"]["status"],
                result["pillars"]["rvol"]["status"], e.get("rvol_20d"))

    expected = {"exact": (1000000, "PASS", "PASS", 5.0),
                "below": (1000000, "PASS", "FAIL", 20000000/4000001)}
    for case in ("short", "fraction", "no_daily"):
        expected[case] = (1000000, "PASS", "UNKNOWN", None)
    for case in ("no_display", "wrong_live", "wrong_daily", "wrong_session", "reconnect",
                 "early", "duplicate", "stale", "zero", "wrong_contract", "wrong_exchange",
                 "fractional_live", "wrong_server", "late_callback", "wrong_basis", "old_history"):
        expected[case] = (None, "UNKNOWN", "UNKNOWN", None)
    failures = {}
    for case, want in expected.items():
        actual = run(case)
        if actual != want:
            failures[case] = actual
    if failures:
        raise ValueError(f"MDC synthetic volume checks failed: {failures}")
    # Price-only recovery cannot turn the synthetic stale volume into authority.
    from src.strategies.ross_momentum.observation_selection import remember_closes
    from threading import RLock
    from zipfile import ZipFile
    source = "src/strategies/ross_momentum/observation_selection.py"
    with ZipFile(app.parent / "RossReplay.pyz") as replay, ZipFile(app.parent / "FocusBars.zip") as stream:
        if replay.read(source) != stream.read(source):
            raise ValueError("mismatched Engine 1 modules")
    capture = g["ContextCapture"]()
    capture.context_id, capture.lock, capture.fault = 50000, RLock(), None
    requests = []
    capture.reqHistoricalData = lambda *args: requests.append(args)
    leaders = [(i, SimpleNamespace(symbol=f"X{i}", conId=i)) for i in range(1, 8)]
    for tick in range(16):
        capture.advance_context(leaders, tick, clock(0), preparing=True)
    if len(requests) != 4:
        raise ValueError("preparation exceeded historical pacing cap")
    capture.context[50001]["state"] = "EMPTY"
    for tick in range(16, 30):
        capture.advance_context(leaders, tick, clock(0), preparing=True)
    if ([r[1].conId for r in requests] != [1, 2, 3, 4, 5]
            or any(r[3:8] != ("35 D", "1 day", "TRADES", 1, 1) for r in requests)):
        raise ValueError("previous-close preparation mismatch")
    cache = {}
    daily = dict(identity, kind="daily", state="COMPLETE", duration="35 D", request_id=45,
                 requested_utc=clock(-1), ended_utc=clock(0), bar_size="1 day", format_date=1,
                 use_rth=1, what="TRADES", items=[dict(date=days[0], ohlc=[4]*4,
                                                      volume="200000", received_utc=clock(0))])
    remember_closes(cache, [daily], days[0], at, epoch)
    cached, = cache.values()
    sample = quote(2)
    sample["first_complete"]["raw_volume_received_utc"] = clock(-1)
    meta = dict(status="SAMPLED", server_version=190, connection_epoch=epoch,
                calibrations={}, float_receipts=[], capture_start_utc=clock(1))
    line, = g["evidence_rows"]([sample], [cached], meta, at)
    evidence = json.loads(line)
    result = select(sample["first_complete"], evidence, [cached], days[0], at + timedelta(seconds=2))
    if (evidence.get("price_valid") is not True or evidence["quote_valid"]
            or result["pillars"]["gain_pct"] != dict(status="PASS", value=25.0, reason=None)
            or result["state"] == "SELECTED" or result["pillars"]["volume"]["status"] != "UNKNOWN"
            or result["pillars"]["rvol"]["status"] != "UNKNOWN"):
        raise ValueError("price and volume independence check failed")
    print(f"MDC synthetic volume and RVOL checks passed: {len(expected)}")


if __name__ == "__main__":
    check(Path(sys.argv[1]).resolve())
