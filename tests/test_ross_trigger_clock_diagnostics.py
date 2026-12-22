from datetime import datetime, timezone, timedelta
import pytest
from tools.ross.trigger_diagnostics import explain

def at(n):
    return datetime(2026,12,22,15,tzinfo=timezone.utc)+timedelta(seconds=n)

event=dict(symbol='ABC',con_id=12,bar_close_utc=at(0).isoformat(),decision_utc=at(1).isoformat())
book=dict(first_price_ready=dict(frozen_utc=at(2).isoformat(),quote_id=7,sample_issue='UNALIGNED_RAW_VOLUME'))

@pytest.mark.parametrize("lag,end,expected",[
    (9,20,"BEFORE_DEADLINE"),(10,20,"AT_OR_AFTER_DEADLINE"),
    (11,20,"AT_OR_AFTER_DEADLINE"),(10,6,"TRUNCATED_WINDOW"),(25,20,"NO_LATER_RECEIPT_IN_SEGMENT")])
def test_volume_deadline(lag,end,expected):
    result=explain(event,book,{("ABC",12,7):[at(2),at(lag)],("ABC",12,8):[at(3)]},at(end))
    assert result["volume_followup"]==expected
    assert result["execution_allowed"] is False
    assert result["next_volume_lag_s"] == (lag-2 if lag<=end else None)

def test_missing_pair_and_wrong_time():
    assert explain(event,dict(receipt_clocks=dict(samples=2,paired=0)),{},at(12))["stage"]=="NO_RECENT_PAIR"
    assert explain(event,{}, {},at(12))["stage"]=="NO_VALID_SAMPLES"
    with pytest.raises(ValueError):
        explain(dict(event,decision_utc=at(3).isoformat()),book,{},at(12))
