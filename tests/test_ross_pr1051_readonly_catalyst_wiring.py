from __future__ import annotations

from src.ibkr.market_data_client import HistoricalDataResult

from quote_fixtures import current_broker_quote, current_broker_time

import json
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from src.config.config_resolver import set_config_overrides
from src.scanner import scanner_runner
from src.scanner.providers.base import IntradayStats, QuoteData
from src.scanner.scanner_contract import scanner_request_from_policy
from src.strategies.ross_momentum.strategy_policy import RossMomentumPolicy
from test_news_catalyst_lifecycle_audit import lifecycle, CANDIDATE
from ross_rvol_test_support import strict_rvol_receipts


class _RuntimeProvider:
    source_name = "IBKR"

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = {str(row["symbol"]).upper(): row for row in rows}
        self._symbols = [str(row["symbol"]).upper() for row in rows]
        self.last_scan_details = {
            "selected_location_code": "STK.US.MAJOR",
            "selected_scan_code": "TOP_PERC_GAIN",
            "returned_rows": len(self._symbols),
            "retry_attempts": 0,
            "retry_exhausted": False,
            "symbol_details": {
                symbol: {
                    "conId": 951_000 + idx,
                    "secType": "STK",
                    "exchange": "SMART",
                    "primaryExchange": "NASDAQ",
                    "tradingClass": symbol,
                    "localSymbol": symbol,
                    "currency": "USD",
                }
                for idx, symbol in enumerate(self._symbols, start=1)
            },
        }
        self.adv20_lookback_days = 20

    def set_adv20_lookback_days(self, lookback_days: int) -> None:
        self.adv20_lookback_days = lookback_days

    def _volume_receipts(self, symbol: str):
        row = self._rows[symbol.upper()]
        identity = self.last_scan_details["symbol_details"][symbol.upper()]
        return strict_rvol_receipts(
            symbol=symbol, con_id=identity["conId"], shares=int(row.get("volume", 1_600_000)),
            average=int(row.get("avg_volume", 200_000)), request_id=identity["conId"] + 10_000,
            observed_at=current_broker_time(), primary_exchange=identity["primaryExchange"],
            trading_class=identity["tradingClass"], local_symbol=identity["localSymbol"],
        )

    def connect(self) -> None:
        return None

    def disconnect(self) -> None:
        return None

    def get_top_gainers(self, limit: int, request=None) -> list[str]:
        return self._symbols[:limit]

    def get_quote(self, symbol: str) -> QuoteData:
        row = self._rows[symbol.upper()]
        last = float(row.get("last", 7.0))
        prev_close = float(row.get("prev_close", 5.0))
        pct_change = round(((last - prev_close) / prev_close) * 100.0, 2)
        volume_evidence, _basis = self._volume_receipts(symbol)
        return QuoteData(timestamp_source='LAST_TRADE',
            symbol=symbol,
            bid=float(row.get("bid", 6.99)),
            ask=float(row.get("ask", 7.01)),
            last=last,
            vwap=last,
            open=prev_close,
            high=round(last * 1.05, 2),
            low=round(last * 0.95, 2),
            close=prev_close,
            change_percent=pct_change,
            volume=float(row.get("volume", 1_600_000)),
            timestamp_utc=current_broker_time().isoformat(),
            request_id=volume_evidence["request_id"],
            data_quality_flags=tuple(row.get("data_quality_flags", ()) or ()),
            volume_evidence=volume_evidence,
        )

    def get_prev_close(self, symbol: str) -> float:
        return float(self._rows[str(symbol).upper()].get("prev_close", 5.0))

    def get_intraday_stats(self, symbol: str) -> IntradayStats:
        row = self._rows[symbol.upper()]
        volume = int(row.get("volume", 1_600_000))
        avg_volume = int(row.get("avg_volume", 200_000))
        rvol = round(volume / avg_volume, 2) if avg_volume else None
        _evidence, adv20_basis = self._volume_receipts(symbol)
        return IntradayStats(historical_outcome="COMPLETE_BARS", historical_end_received=True,
            current_intraday_volume=volume,
            current_volume_source_label="PR1051_TEST",
            average_daily_volume_20d=avg_volume,
            average_daily_volume_window_days=20,
            relative_volume=rvol,
            relative_volume_category="HIGH" if rvol and rvol >= 3.0 else "NORMAL",
            volume_velocity_5m=None,
            volume_velocity_15m=None,
            volume_data_quality_flag="PR1051_TEST",
            adv20_volume_basis=adv20_basis,
        )

    def get_float(self, symbol: str) -> int | None:
        return int(self._rows[symbol.upper()].get("float_shares", 5_000_000))

    def get_previous_rth_close(self, identity) -> float:
        symbol = str(getattr(identity, "symbol", identity)).upper()
        return self.get_prev_close(symbol)

    def get_average_daily_volume(self, identity, window: int) -> tuple[int, int]:
        symbol = str(getattr(identity, "symbol", identity)).upper()
        return int(self._rows[symbol].get("avg_volume", 200_000)), min(window, 20)

    def get_daily_bars(self, identity, lookback_days: int, **kwargs):
        symbol = str(getattr(identity, "symbol", identity)).upper()
        prev_close = self.get_prev_close(symbol)
        avg_volume, window = self.get_average_daily_volume(symbol, lookback_days)
        bars = [
            SimpleNamespace(date=f"2026-01-{idx + 1:02d}", close=prev_close, volume=avg_volume)
            for idx in range(window)
        ]
        return HistoricalDataResult("COMPLETE_BARS" if bars else "COMPLETE_EMPTY",tuple(bars),True)


@pytest.fixture(autouse=True)
def _reset_runtime_state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("NEWS_CACHE_FILE", str(tmp_path / "pr1051_news_cache.json"))
    scanner_runner.reset_scanner_runtime_state(clear_persistent_provider=True)
    scanner_runner._FLOAT_CACHE_STATE = {"mtime_ns": None, "data": {}}
    scanner_runner._NEWS_CACHE = {}
    set_config_overrides({})
    yield
    scanner_runner.reset_scanner_runtime_state(clear_persistent_provider=True)
    scanner_runner._FLOAT_CACHE_STATE = {"mtime_ns": None, "data": {}}
    scanner_runner._NEWS_CACHE = {}
    set_config_overrides({})


def _configure_readonly(*, news_enabled: bool) -> None:
    set_config_overrides(
        {
            "RUN_MODE": "READ_ONLY",
            "RUN_MODE_EFFECTIVE": "READ_ONLY",
            "EXECUTION_ENABLED": False,
            "EXECUTION_ENABLED_EFFECTIVE": False,
            "IBKR_API_WRITE_ALLOWED": False,
            "IBKR_ORDER_SUBMISSION_ENABLED": False,
            "SCANNER_DATA_SOURCE": "IBKR",
            "SCANNER_MODE": "LIVE_READONLY",
            "IBKR_FALLBACK_ENABLED": False,
            "NEWS_ENABLED": news_enabled,
            "ROSS_VALIDATION_OVERRIDE_ENABLED": False,
            "ALLOW_UNKNOWN_FLOAT": False,
        }
    )


def _policy():
    return replace(
        RossMomentumPolicy().stock_selection,
        top_gainers_n=1,
        max_symbols_per_cycle=1,
        watchlist_limit_k=1,
        focus_limit_m=1,
        require_catalyst=True,
        session_allowlist=("RTH_OPEN", "PRE", "RTH_MID", "RTH_LATE", "AH", "OVN"),
        ranking_intent="ROSS_MOMENTUM_STOCK_SELECTION",
    )


def _row(symbol: str = "PR51A") -> dict[str, Any]:
    return {'quote_evidence': current_broker_quote(),
        "symbol": symbol,
        "last": 7.0,
        "prev_close": 5.0,
        "bid": 6.99,
        "ask": 7.01,
        "volume": 1_600_000,
        "avg_volume": 200_000,
        "float_shares": 5_000_000,
    }


def _seed_float_cache(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, symbol: str = "PR51A") -> None:
    cache_path = tmp_path / "float_cache.json"
    cache_path.write_text(
        json.dumps(
            {
                symbol: {
                    "float_value": 5_000_000,
                    "float_source": "PR1051_TEST",
                    "float_asof": "2026-08-19T00:00:00+00:00",
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(scanner_runner, "_resolve_float_cache_path", lambda: cache_path)
    scanner_runner._FLOAT_CACHE_STATE = {"mtime_ns": None, "data": {}}


def _summary(*, total: int = 2, failures: int = 0, reason: str | None = None):
    return SimpleNamespace(
        total_sources=total,
        failure_count=failures,
        failures_by_domain={"news.example": {"TIMEOUT": failures}} if failures else {},
        reason=reason,
    )


def _headline(title: str, *, age_seconds: int = 300):
    return scanner_runner.Headline(
        title=title,
        source="PR1051_NEWS",
        published_ts=time.time() - age_seconds,
        url="https://news.example/pr1051",
    )


def _patch_news(monkeypatch: pytest.MonkeyPatch, headlines: list[Any], summary=None) -> None:
    resolved_summary = summary or _summary()

    def fake_fetch(symbols, sources, lookback_hours=24.0, request_timeout_s=5.0, **kwargs):
        return {symbol: list(headlines) for symbol in symbols}, resolved_summary

    def fake_extended_fetch(symbols, sources, lookback_hours=24.0, request_timeout_s=5.0, **kwargs):
        return {symbol: [] for symbol in symbols}, _summary(total=len(sources), failures=0)

    monkeypatch.setattr(scanner_runner, "fetch_fast_headlines_for_symbols", fake_fetch)
    monkeypatch.setattr(scanner_runner, "fetch_headlines_for_symbols", fake_extended_fetch)


def _run_cycle(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, news_enabled: bool, headlines: list[Any], summary=None):
    _configure_readonly(news_enabled=news_enabled)
    _seed_float_cache(monkeypatch, tmp_path)
    _patch_news(monkeypatch, headlines, summary)
    policy = _policy()
    return scanner_runner.run_scanner_cycle(
        mode="READONLY",
        policy=policy,
        scanner_request=scanner_request_from_policy(policy, strategy_name="ross_momentum"),
        provider=_RuntimeProvider([_row()]),
        forced_session_label="RTH_OPEN",
        forced_session_source="PR1051_TEST",
    )


def test_pr1051_news_config_disabled_fails_closed_with_diagnostics(monkeypatch, tmp_path: Path) -> None:
    payload = _run_cycle(monkeypatch, tmp_path, news_enabled=False, headlines=[])

    news = payload["diagnostics"]["news"]
    assert payload["focus_m_symbols"] == []
    assert news["news_skipped"] is True
    assert news["provider_status"] == "provider_disabled"
    assert news["result_status_counts"] == {"provider_disabled": 1}
    assert payload["float_focus_diagnostics"]["focus_drop_reason_counts"] == {"DROP_CATALYST_UNAVAILABLE": 1}


@pytest.mark.parametrize('mode,news_enabled,expected_focus,expected_status,identity_case',[
    ('PAPER',True,['JPM'],None,'ross'),
    ('PAPER',False,[],'provider_disabled','ross'),
    ('LIVE',True,[],'provider_disabled_for_live','ross'),
    ('PAPER',True,['JPM'],None,'ross_maintenance'),
    ('PAPER',True,['JPM'],None,'ross_default_request'),
    ('PAPER',True,None,'provider_disabled_for_paper','mean_reversion'),
    ('PAPER',True,None,'provider_disabled_for_paper','statistical_intraday_momentum'),
    ('PAPER',True,[],'provider_disabled_for_paper','policy_name'),
    ('PAPER',True,[],'provider_disabled_for_paper','request_policy_name'),
    ('PAPER',True,[],'provider_disabled_for_paper','policy_ranking'),
    ('PAPER',True,[],'provider_disabled_for_paper','request_ranking'),
    ('PAPER',True,[],'provider_disabled_for_paper','request_strategy'),
])
def test_paper_full_scan_reads_canonical_cache_while_live_and_disabled_remain_closed(
        lifecycle,monkeypatch,tmp_path,mode,news_enabled,expected_focus,expected_status,identity_case):
    """Actual scanner mode/policy and Focus; external provider facts only."""
    from src.config import config_resolver
    from src.domain import quote_freshness
    from src.news.batch_rss_adapter import BatchRssNewsIntelligenceProvider
    from src.news.maintenance import NewsMaintenance
    life=lifecycle
    life.clock.current=life.clock.current.replace(hour=13,minute=35,second=30,microsecond=0)
    monkeypatch.setattr(quote_freshness,'datetime',life.clock)
    config_resolver.set_config_overrides(dict(config_resolver._CONFIG_OVERRIDES,
        RUN_MODE=mode,RUN_MODE_EFFECTIVE=mode,EXECUTION_ENABLED=False,EXECUTION_ENABLED_EFFECTIVE=False,
        IBKR_READONLY_ENABLED=True,IBKR_API_WRITE_ALLOWED=False,IBKR_ORDER_SUBMISSION_ENABLED=False,
        SCANNER_DATA_SOURCE='IBKR',SCANNER_MODE='LIVE_READONLY',IBKR_FALLBACK_ENABLED=False,
        NEWS_ENABLED=news_enabled,ROSS_VALIDATION_OVERRIDE_ENABLED=False,ALLOW_UNKNOWN_FLOAT=False))
    life.service.get_news((CANDIDATE,),life.request,life.policy)
    before=life.store.cache_path.read_bytes();calls=life.provider.calls
    def forbidden(*args,**kwargs):pytest.fail('PAPER cache consumption cannot acquire or publish')
    monkeypatch.setattr(life.provider,'get_news',forbidden)
    monkeypatch.setattr(BatchRssNewsIntelligenceProvider,'get_news',forbidden)
    monkeypatch.setattr(life.store,'write',forbidden)
    monkeypatch.setattr(life.store,'write_with_retrieval_metadata',forbidden)
    monkeypatch.setattr(scanner_runner,'_news_intelligence_service_for_scanner',lambda:life.service)
    _seed_float_cache(monkeypatch,tmp_path,symbol='JPM')
    provider=_RuntimeProvider([_row('JPM')])
    provider.last_scan_details['symbol_details']['JPM'].update(longName=CANDIDATE.company_name,
        aliases=CANDIDATE.aliases)
    actual_enrich=scanner_runner._enrich_news_context;read_flags=[]
    def observed_enrich(*args,**kwargs):
        read_flags.append(kwargs.get('cache_only',False))
        return actual_enrich(*args,**kwargs)
    monkeypatch.setattr(scanner_runner,'_enrich_news_context',observed_enrich)
    policy=_policy()
    request=scanner_request_from_policy(policy,strategy_name='ross_momentum')
    if identity_case=='mean_reversion':
        from src.strategies.mean_reversion.scanner_policy import mean_reversion_stock_selection_spec
        policy=mean_reversion_stock_selection_spec()
        request=scanner_request_from_policy(policy,strategy_name='mean_reversion')
    elif identity_case=='statistical_intraday_momentum':
        from src.strategies.statistical_intraday_momentum.strategy_policy import statistical_stock_selection_spec
        policy=statistical_stock_selection_spec()
        request=scanner_request_from_policy(policy,strategy_name='statistical_intraday_momentum')
    elif identity_case=='policy_name':policy=replace(policy,policy_name='MEAN_REVERSION')
    elif identity_case=='request_policy_name':request=replace(request,policy_name='MEAN_REVERSION')
    elif identity_case=='policy_ranking':policy=replace(policy,ranking_intent='MEAN_REVERSION_STOCK_SELECTION')
    elif identity_case=='request_ranking':request=replace(request,ranking_intent='MEAN_REVERSION_STOCK_SELECTION')
    elif identity_case=='request_strategy':request=replace(request,strategy_name='mean_reversion')
    elif identity_case=='ross_default_request':request=scanner_request_from_policy(policy)
    maintenance=NewsMaintenance(store=life.store) if identity_case!='ross' else None
    maintenance_reads=[]
    if maintenance is not None:
        monkeypatch.setattr(maintenance,'submit',forbidden)
        actual_read=maintenance.read
        def observed_read(candidates,news_request,retrieval_policy):
            maintenance_reads.append(retrieval_policy)
            assert retrieval_policy.network_allowed is False and retrieval_policy.allow_cache_write is False
            assert retrieval_policy.refresh_mode=='cache_only'
            return actual_read(candidates,news_request,retrieval_policy)
        monkeypatch.setattr(maintenance,'read',observed_read)
    try:
        payload=scanner_runner.run_scanner_cycle(mode='READONLY',policy=policy,
            scanner_request=request,news_maintenance=maintenance,
            provider=provider,forced_session_label='RTH_OPEN',forced_session_source='PAPER_CACHE_ONLY_TEST')
        if expected_focus is not None:assert payload['focus_m_symbols']==expected_focus
        news=payload['diagnostics']['news']
        if expected_status is not None:
            assert news['provider_status']==expected_status and news['news_skipped'] is True
            assert read_flags==[] and maintenance_reads==[]
        else:
            assert read_flags and all(read_flags) and news['news_skipped'] is False
            assert news['confirmed_catalyst_count']==1
            if maintenance is not None:assert maintenance_reads
        if maintenance is not None:
            assert maintenance.stats['submitted']==0 and maintenance.threads==[] and maintenance.lifecycles==[]
        assert life.store.cache_path.read_bytes()==before and life.provider.calls==calls
    finally:
        if maintenance is not None:assert maintenance.close()


def test_pr1070_runtime_news_deadline_skip_is_not_reported_as_provider_disabled() -> None:
    diagnostics = scanner_runner._disabled_news_diagnostics(
        news_enabled=True,
        run_mode="READ_ONLY",
        explicit_mock=False,
        symbols=["PR70A"],
        status_override="news_skipped_runtime_deadline",
    )

    assert diagnostics.provider_status == "news_skipped_runtime_deadline"
    assert diagnostics.failure_reason == "news_skipped_runtime_deadline"
    assert diagnostics.result_status_counts == {"news_skipped_runtime_deadline": 1}
    assert diagnostics.symbols_by_status == {"news_skipped_runtime_deadline": ["PR70A"]}


@pytest.mark.parametrize(
    ("summary", "expected"),
    [
        (_summary(total=2, failures=2, reason="feedparser_missing"), "provider_unavailable"),
        (_summary(total=2, failures=2, reason=None), "provider_request_failure"),
    ],
)
def test_pr1051_provider_unavailable_or_request_failure_is_data_unavailable(monkeypatch, summary, expected) -> None:
    _patch_news(monkeypatch, [], summary)

    news_by_symbol, diagnostics = scanner_runner._enrich_news_context(["PR51A"], "IBKR")

    assert diagnostics.provider_status == expected
    assert diagnostics.result_status_counts == {expected: 1}
    assert news_by_symbol["PR51A"]["news_available"] is False
    assert news_by_symbol["PR51A"]["ross_catalyst_valid"] is False


def test_pr1051_no_recent_news_is_absent_not_confirmed(monkeypatch) -> None:
    _patch_news(monkeypatch, [], _summary())

    news_by_symbol, diagnostics = scanner_runner._enrich_news_context(["PR51A"], "IBKR")

    assert diagnostics.provider_status == "available"
    assert diagnostics.result_status_counts == {"no_recent_news": 1}
    assert news_by_symbol["PR51A"]["news_available"] is True
    assert news_by_symbol["PR51A"]["ross_catalyst_valid"] is False


def test_pr1051_news_present_but_non_qualifying_is_not_catalyst(monkeypatch, tmp_path: Path) -> None:
    payload = _run_cycle(
        monkeypatch,
        tmp_path,
        news_enabled=True,
        headlines=[_headline("PR51A mentioned in morning market wrap")],
    )

    news = payload["diagnostics"]["news"]
    assert payload["focus_m_symbols"] == []
    assert news["news_skipped"] is False
    assert news["provider_status"] == "available"
    assert news["news_present_non_qualifying_count"] == 1
    assert payload["float_focus_diagnostics"]["focus_drop_reason_counts"] == {"DROP_NO_CATALYST": 1}


def test_pr1051_confirmed_catalyst_can_pass_existing_focus_gate(monkeypatch, tmp_path: Path) -> None:
    payload = _run_cycle(
        monkeypatch,
        tmp_path,
        news_enabled=True,
        headlines=[_headline("PR51A reports earnings beat and raises guidance")],
    )

    news = payload["diagnostics"]["news"]
    assert payload["watchlist_k_symbols"] == ["PR51A"]
    assert payload["focus_m_symbols"] == ["PR51A"]
    assert news["news_skipped"] is False
    assert news["provider_status"] == "available"
    assert news["confirmed_catalyst_count"] == 1


def test_pr1051_focus_stage_catalyst_drop_precedes_earlier_unknown_float() -> None:
    usable_float_drop = {
        "symbol": "FLUNKF",
        "last_price": 7.0,
        "bid": 6.99,
        "ask": 7.01,
        "volume": 1_600_000,
    }
    focus_drop = {
        "symbol": "PR51A",
        "last_price": 7.0,
        "bid": 6.99,
        "ask": 7.01,
        "volume": 1_600_000,
        "focus_drop_reason": "DROP_NO_CATALYST",
    }

    diagnostics = scanner_runner._float_focus_failure_diagnostics(
        evaluated_contexts=[usable_float_drop, focus_drop],
        watchlist_contexts=[focus_drop],
        focus_symbols=[],
        drop_ledger={"FLUNKF": "DROP_FLOAT_UNKNOWN"},
    )

    assert diagnostics["focus_empty_explanation"] == "USABLE_MARKET_DATA_BUT_CATALYST_NEWS_FAILURE"
    assert diagnostics["usable_market_data_but_unknown_float_symbols"] == ["FLUNKF"]
    assert diagnostics["usable_market_data_but_catalyst_news_failure_symbols"] == ["PR51A"]


def test_readonly_cycle_logs_without_bypassing_catalyst(monkeypatch, tmp_path, capsys):
    payload = _run_cycle(monkeypatch, tmp_path, news_enabled=False, headlines=[])
    traces = [json.loads(line.split(" ", 1)[1]) for line in capsys.readouterr().out.splitlines()
              if line.startswith("[ROSS][SHADOW_V1] ")]
    assert len(traces) == 1
    assert traces[0]["decision"] == "RECOVER_DATA"
    assert traces[0]["actual_drop"] == "DROP_CATALYST_UNAVAILABLE"
    assert payload["focus_m_symbols"] == []
