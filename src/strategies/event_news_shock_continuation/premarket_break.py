"""Measured premarket-high gap continuation for complete US equity SIM histories."""

from datetime import timedelta
from statistics import mean

from src.strategies.common.intraday_replay import bound_replay_history
from src.utils.time_utils import to_ny_time


def measure_premarket_break(replay, bars, quote, scored, window):
    minute = timedelta(minutes=1)
    open_time = window.current_open
    start = to_ny_time(open_time).replace(hour=4, minute=0)
    current = bars[-1]
    prior = replay.prior_close_history
    pre = replay.premarket_history
    if scored > open_time:
        return None
    for history, expected_rth, cutoff in ((prior, 1, open_time), (pre, 0, current.timestamp)):
        receipt = bound_replay_history(history, row=replay.candidate, assessed_at=cutoff)
        if receipt is None or history.contract_identity != replay.history.contract_identity:
            return None
        request, _, completed = receipt
        if (request.bar_size_setting != "1 min" or request.what_to_show != "TRADES"
                or type(request.use_rth) is not int or request.use_rth != expected_rth
                or type(request.format_date) is not int or request.format_date != 2
                or request.timestamp_semantics != "UTC_BAR_START" or request.chart_options_empty is not True
                or not history or completed < history[-1].timestamp + minute):
            return None
    if len({prior.request_id, pre.request_id, replay.history.request_id}) != 3:
        return None
    if (len(prior) != 1 or prior[0].timestamp + minute != window.previous_close
            or prior[0].volume <= 0 or prior[0].close != replay.candidate.prev_close):
        return None
    if len(pre) != (open_time - start) // minute or any(
        bar.timestamp != start + index * minute or bar.volume <= 0 for index, bar in enumerate(pre)
    ):
        return None
    high = max(bar.high for bar in pre)
    gap_floor = prior[0].close
    if (not any(bar.timestamp >= scored and bar.high == high for bar in pre)
            or bars[0].open <= gap_floor or min(bar.low for bar in bars) <= gap_floor
            or max(bar.high for bar in bars[:-1]) > high or current.close <= high
            or quote.bid <= high or current.volume <= mean(bar.volume for bar in bars[-6:-1])):
        return None
    stop = bars[-2].low
    return high, stop, {
        "range_high": high, "range_low": stop, "premarket_high": high,
        "premarket_start_utc": pre[0].timestamp.isoformat(),
        "previous_regular_close": gap_floor, "premarket_history_id": pre.request_id,
        "prior_close_history_id": prior.request_id, "research_setup_id": "P12-S09",
        "research_variant_id": "PREMARKET_HIGH_BREAK",
    }
