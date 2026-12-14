"""Exercise the existing single-symbol owner without broker dependencies."""
import pytest

from src.strategies.mean_reversion.mean_reversion_strategy_policy import (
    MarketRegimeFacts, MeanReversionPolicyConfig, MeanReversionStrategyPolicy, ScannerFacts,
)


FAMILIES = {
    "enable_failed_breakout_reversion": "FAILED_BREAKOUT_REVERSION",
    "enable_vwap_extension_snapback": "VWAP_EXTENSION_SNAPBACK",
    "enable_ema_stretch_reversion": "EMA_STRETCH_REVERSION",
    "enable_exhaustion_spike_time_reversion": "EXHAUSTION_SPIKE_TIME_REVERSION",
}


def evaluate(long, switch, value=True, match=True):
    last = 90. if long else 110.
    breakout = switch == "enable_failed_breakout_reversion"
    ema = switch == "enable_ema_stretch_reversion"
    spike = switch == "enable_exhaustion_spike_time_reversion"
    cfg = MeanReversionPolicyConfig(
        primary_mean="EMA20" if (ema == match) else "VWAP",
        **{key: value if key == switch else False for key in FAMILIES},
    )
    facts = ScannerFacts(
        symbol="MRV", last=last, bid=last-.01, ask=last+.01, spread=.02,
        vwap=100., ema9=100., ema20=100., atr=5.,
        is_rth=True, minutes_since_open=30, quote_time_valid=True, data_quality_ok=True,
        has_fresh_news=False, halt_flag=False, volume_deceleration_flag=match or not spike,
        failed_breakout_down_flag=breakout and match and long,
        failed_breakout_up_flag=breakout and match and not long,
        rejection_wick_down_flag=long, rejection_wick_up_flag=not long,
    )
    calm = MarketRegimeFacts(
        spy_trending_up=False, spy_trending_down=False, qqq_trending_up=False,
        qqq_trending_down=False, major_macro_event_window=False,
    )
    return MeanReversionStrategyPolicy(cfg).evaluate_symbol(facts, calm)


@pytest.mark.parametrize("long", [True, False])
@pytest.mark.parametrize("switch", FAMILIES)
def test_only_enabled_family_must_match(long, switch):
    approved = evaluate(long, switch)
    assert approved.allowed and approved.setup == FAMILIES[switch]
    assert approved.intent.side.value == ("LONG" if long else "SHORT")
    refused = evaluate(long, switch, match=False)
    assert refused.reason == "NO_MATCHING_ENABLED_SETUP"
    assert not refused.allowed and refused.intent is None


@pytest.mark.parametrize("switch", FAMILIES)
@pytest.mark.parametrize("invalid", ["false", 1, None])
def test_family_permission_requires_boolean(switch, invalid):
    result = evaluate(True, switch, invalid)
    assert result.reason == "INVALID_SETUP_ENABLEMENT"
    assert not result.allowed and result.intent is None
