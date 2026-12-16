from types import SimpleNamespace
import pytest
from src.scanner import scanner_runner as runner


@pytest.mark.parametrize('mode', ['PAPER','LIVE','SIM','READ_ONLY'])
@pytest.mark.parametrize('provider', ['IBKR','REPLAY'])
@pytest.mark.parametrize('end', [None,True,False,1])
def test_shared_lookback_requires_native_read_only_history(monkeypatch, mode, provider, end):
    class Observed(Exception):
        pass

    def inspect(**kwargs):
        assert kwargs['reuse_intraday_lookback'] is (
            mode == 'READ_ONLY' and provider == 'IBKR' and type(end) is bool
        )
        raise Observed

    monkeypatch.setattr(runner, 'get_run_mode', lambda: runner.RunMode[mode])
    monkeypatch.setattr(runner._REFERENCE_RESOLVER, 'resolve', inspect)
    with pytest.raises(Observed):
        runner._resolve_reference_snapshot(
            provider=SimpleNamespace(source_name=provider), symbol='SYNTH', session_label='PRE',
            scan_detail={'conId': 123}, last_price=2., current_volume=1000, intraday_avg_volume_20d=300,
            rth_open_price=None, rth_close_price=None, ibkr_change_pct=None, persisted_pct_change=None,
            intraday_history_end_received=end,
        )
