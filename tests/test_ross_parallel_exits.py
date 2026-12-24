from datetime import datetime, timezone
import json
from types import SimpleNamespace as NS

from src.core.ross_paper_journal import PaperJournal
from src.market_data.candidate_identity import CandidateIdentity
from src.strategies.ross_momentum.observation_management import compare_exits
from tools.ross.exit_scorecard import summarize


def test_five_independent_stocks_same_entry_different_exits():
    for cid, symbol in enumerate(("AAA", "BBB", "CCC", "DDD", "EEE"), 41):
        stock = CandidateIdentity(symbol, con_id=cid, currency="USD")
        ticks = []
        for i, bid in enumerate((999, 1010, 1020, 1024, 1030, 1019)):
            at = datetime.fromtimestamp(1797864000+i, timezone.utc)
            ticks.append((at, bid, bid+1, dict(
                symbol=symbol, con_id=cid, request_id=i+1, frozen_utc=at.isoformat(),
                bid_received_utc=at.isoformat(), ask_received_utc=at.isoformat(),
                last_trade_epoch=int(at.timestamp()))))
        study = compare_exits(stock, ticks, include_3r=True, include_liquidity=True)
        assert study["state"] == "MATCHED"
        policies = study["outcomes"]
        assert policies["FIXED_2R"]["gross_r"] == 2
        assert policies["FIXED_3R"]["gross_r"] == 3
        assert policies["TRAIL_1R"]["exit_reason"] == "TRAILING_STOP"
        assert all(not r["execution_allowed"] for r in policies.values())
        row = dict(state="MATCHED", policies=policies)
        assert summarize([row])["policies"]["FIXED_3R"]["mean_matched_delta_r_vs_2r"] == 1
        assert summarize([dict(row, state="GAPPED")])["policies"]["FIXED_3R"]["mean_matched_delta_r_vs_2r"] is None
        assert compare_exits(stock, ticks[:3], include_3r=True)["state"] == "INCOMPLETE"


def test_scoped_journal(tmp_path):
    log = PaperJournal(tmp_path)
    account = "DU_PRIVATE"
    for cid in (41, 42):
        log.observe(dict(event_type="execDetails", contract=NS(conId=cid),
                         execution=NS(acctNumber=account, orderId=1, execId=str(cid),
                                      side="BOT", shares=1, price=10)), account, 41)
        log.observe(dict(event_type="commissionReport", execId=str(cid), commission=.01), account, 41)
        log.observe(dict(event_type="position", contract=NS(conId=cid),
                         account=account, position=1), account, 41)
    log.close()
    raw = log.path.read_text()
    assert account not in raw
    assert [json.loads(line)["event"] for line in raw.splitlines()] == [
        "START", "EXECUTION_OBSERVED", "COMMISSION", "POSITION", "END"]


def test_invalid_record_invalidates_session(tmp_path):
    log = PaperJournal(tmp_path)
    log.record("SIGNAL", price=float("nan"))
    assert log.failed
    log.close()
    assert json.loads(log.path.read_text().splitlines()[-1])["data"]["incomplete"]


def test_paper_quote_path_preserves_original_receipts(tmp_path):
    from threading import Event, RLock
    from src.adapters.brokers.ibkr.ibkr_client import IbkrClient

    log = PaperJournal(tmp_path)
    ticker = NS(contract=NS(symbol="XYZ", conId=42), marketDataType=1, marketDataTypeConfirmed=True)
    client = NS(_lock=RLock(), _market_update_event=Event(), _market_data={8: {}},
                _quote_callback_ticker=lambda *a, **k: ticker, _freeze_first_complete=lambda _: None,
                _position_connection_epoch=3, _ross_paper_journal=log)
    IbkrClient.tickPrice(client, 8, 1, 5.12, None)
    IbkrClient.tickSize(client, 8, 3, 125)
    log.close()
    bid, size = [r["data"] for r in map(json.loads, log.path.read_text().splitlines())
                 if r["event"] == "QUOTE_FIELD"]
    assert bid["received_at"] == ticker.fieldReceivedAt["bid"]
    assert bid["field"] == "bid" and bid["value"] == 5.12
    assert size["received_at"] == ticker.fieldReceivedAt["ask_size"]
    assert size["epoch"] == 3 and size["request"] == 8 and size["con_id"] == 42
