"""Run an explicitly synthetic P15 walk-forward scenario in an isolated CLI process."""
import argparse
from contextlib import contextmanager, redirect_stdout, redirect_stderr
import os
from dataclasses import asdict, fields, replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from zoneinfo import ZoneInfo

@contextmanager
def _quiet_config():
    """Library startup diagnostics are unrelated to this synthetic-only command."""
    with open(os.devnull, "w") as sink, redirect_stdout(sink), redirect_stderr(sink):
        yield


with _quiet_config():
    from src.config.config_resolver import set_config_overrides
    from src.ibkr.market_data_client import HistoricalDataResult, historical_request_spec
    from src.market_data.candidate_identity import CandidateIdentity
    from src.scanner.result_models import CandidateMetrics
    from src.strategies.common.candles.candle_types import Candle
    from src.strategies.pairs_divergence_reversion.paired_replay import LegQuote, ShortLocate
    from src.strategies.pairs_divergence_reversion.research import PairResearchLeg
    from src.strategies.pairs_divergence_reversion.walk_forward import PairFold, evaluate_folds

SCHEMA = "p15.synthetic_walk_forward.v1"
LABEL = "SYNTHETIC_OFFLINE_ONLY_NO_EMPIRICAL_PERFORMANCE"


def _time(value):
    dt = datetime.fromisoformat(value)
    if dt.utcoffset() is None:
        raise ValueError("timezone-aware timestamp required")
    return dt


def _leg(data):
    symbol, cid = data["symbol"], data["con_id"]
    identity = CandidateIdentity(symbol=symbol, con_id=cid, sec_type="STK", currency="USD")
    row = CandidateMetrics(**{**dict.fromkeys(f.name for f in fields(CandidateMetrics)),
                              "symbol":symbol, "con_id":cid, "data_quality_ok":True})
    spec = historical_request_spec(end_date_time="", duration_str="1 Y", bar_size_setting="1 day",
                                  what_to_show="ADJUSTED_LAST", use_rth=1, format_date=1,
                                  keep_up_to_date=False, chart_options=[])
    spec = replace(spec, timestamp_semantics="SIM_SESSION_CLOSE")

    def history(capture):
        bars = tuple(Candle(p,p,p,p,10000,_time(t)) for t,p in capture["close_observations"])
        return HistoricalDataResult("COMPLETE_BARS", bars=bars, end_received=True,
                                    request_id=capture["request_id"], contract_identity=identity,
                                    dispatched_contract_identity=identity, request_spec=spec,
                                    request_dispatched_at_utc=capture["dispatched_at"],
                                    completed_at_utc=capture["completed_at"])
    return PairResearchLeg(row, history(data["formation"]), history(data["outcomes"]))


def _fold(data):
    def quotes(key):
        return tuple(LegQuote(**dict(q, stamp=_time(q["stamp"]))) for q in data[key])
    locates = tuple(ShortLocate(**dict(r, observed=_time(r["observed"]),valid_until=_time(r["valid_until"])))
                    for r in data["locates"])
    return PairFold(_time(data["selected_at"]), _time(data["decision_at"]), tuple(map(_leg,data["legs"])),
                    quotes("entry_quotes"), quotes("exit_quotes"), locates,
                    _leg(data["factor"]) if data.get("factor") else None, tuple(map(_leg,data.get("peers",[]))))


def demo():
    first = datetime(2026,10,1,16,tzinfo=ZoneInfo("America/New_York"))
    calendar, closes = {}, []
    for i in range(34):
        session = first+timedelta(days=i)
        open_day = session.weekday()<5
        calendar[session.date().isoformat()] = (dict(status="OPEN",pre_start="04:00",rth_open="09:30",
            rth_close="16:00",opening_end="10:30") if open_day else dict(status="CLOSED",reason="weekend"))
        if open_day:
            closes.append(session.astimezone(timezone.utc))
    dates = closes[1:23]
    legs = []
    for cid,symbol,prices in [(42,"TEST_A",[99,101]*10+[100,103]),(73,"TEST_B",[100]*22)]:
        def capture(req, stamps, values):
            dt = stamps[-1]+timedelta(minutes=1)
            return dict(request_id=req,dispatched_at=dt.isoformat(),completed_at=(dt+timedelta(seconds=1)).isoformat(),
                        close_observations=list(zip((t.isoformat() for t in stamps), values)))
        legs.append(dict(symbol=symbol,con_id=cid,formation=capture(cid*10,dates[:-2],prices[:-2]),
                         outcomes=capture(cid*10+1,dates[-2:],prices[-2:])))
    now = closes[23]-timedelta(hours=6)
    later = now+timedelta(minutes=10)
    def quotes(at,a,b):
        return [dict(con_id=cid,stamp=at.isoformat(),bid=price,ask=price+.10,bid_size=100,ask_size=100)
                for cid,price in [(42,a),(73,b)]]
    fold = dict(selected_at=(dates[-3]+timedelta(minutes=2)).isoformat(),decision_at=now.isoformat(),
                legs=legs,entry_quotes=quotes(now,103,100),exit_quotes=quotes(later,101,100),
                locates=[dict(con_id=42,observed=now.isoformat(),valid_until=later.isoformat(),shares=10,annual_rate=.10)])
    return dict(schema=SCHEMA, calendar=calendar, folds=[fold], method="LOG_RATIO",family="SF_ZSCORE_EXTREME",
                left_lots=10,right_lots=10,holding_seconds=600,fee_per_share=.01)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--demo",action="store_true")
    group.add_argument("--input",type=Path,help="explicit synthetic scenario JSON")
    group.add_argument("--print-example",action="store_true",help="print complete editable synthetic input")
    args = parser.parse_args(argv)
    if args.print_example:
        print(json.dumps(demo(),indent=2))
        return 0
    try:
        data = demo() if args.demo else json.loads(args.input.read_text(encoding="utf-8-sig"))
        if data["schema"] != SCHEMA:
            raise ValueError("explicit synthetic scenario schema required")
        coverage = dict(schema="market.session_coverage.v1",authority="NYSE",
                        source_url="https://www.nyse.com/markets/hours-calendars",version="synthetic-v1",
                        review_reference="offline synthetic scenario only",days=data["calendar"])
        with _quiet_config():
            set_config_overrides(dict(RUN_MODE="SIM", MARKET_SESSION_COVERAGE=json.dumps(coverage),
                                      MARKET_HOLIDAYS=set(), MARKET_HALF_DAYS=set(), SESSION_PHASE_OVERRIDE=""))
            results = evaluate_folds(map(_fold,data["folds"]), method=data["method"], family=data["family"],
                                     left_lots=data["left_lots"],right_lots=data["right_lots"],
                                     fee_per_share=data["fee_per_share"],holding_period=timedelta(seconds=data["holding_seconds"]))
    except (ValueError,TypeError,KeyError,OSError) as exc:
        parser.exit(2, f"{LABEL}: {exc}\n")
    finally:
        with _quiet_config():
            set_config_overrides(None)
    print(json.dumps(dict(evidence=LABEL,broker_orders=0,folds=[asdict(r) for r in results]),default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
