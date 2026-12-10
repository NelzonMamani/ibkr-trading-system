"""Conservative long-side news continuation variants for offline replay.

Each rule qualifies a completed local range break. All numerical choices are
research assumptions. A higher-timeframe filter or another article alone cannot
produce an entry. Sources, directions and novelty are supplied replay evidence.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from fractions import Fraction

from src.market_data.candidate_identity import CandidateIdentity
from src.news.news_intelligence_contract import NewsEvidence
from src.strategies.common.intraday_replay import aware_time


@dataclass(frozen=True)
class SecondaryNewsFact:
    """A distinct, explicitly attributed material development with its own score time."""
    identity: CandidateIdentity
    parent_evidence_id: str
    news: NewsEvidence
    score_assessed_at: datetime
    incremental_fact: str
    direction: str


def context_break(setup_code, bars, base, resistance, previous_close, scored, primary, secondary):
    """Return family-specific audit fields or None for an unqualified range break."""
    current = bars[-1]
    opened = bars[0]
    if any(bar.volume <= 0 for bar in bars):
        return None
    if setup_code == "P12-S06":
        if scored > opened.timestamp or len(bars) <= 5:
            return None
        opening_high = max(bar.high for bar in bars[:5])
        if (current.close <= opening_high or current.close <= resistance
                or any(bar.close > opening_high for bar in bars[5:-1])):
            return None
        return {"opening_high": opening_high, "context_failure_level": max(opening_high, resistance)}
    if setup_code == "P12-S08":
        # Five-minute periods align with the session open. Exclude the trigger minute
        # and every incomplete period from this higher-timeframe measurement.
        completed = (len(bars) - len(base) - 1) // 5 * 5
        if completed < 10:
            return None
        early, late = bars[completed - 10:completed - 5], bars[completed - 5:completed]
        early_high, late_low = max(bar.high for bar in early), min(bar.low for bar in late)
        if (scored > early[0].timestamp or late[-1].close <= early_high
                or late_low <= min(bar.low for bar in early) or current.close <= late[-1].close):
            return None
        return {"prior_five_minute_high": early_high, "confirmed_five_minute_close": late[-1].close,
                "context_failure_level": max(resistance, late[-1].close)}
    if setup_code in ("P12-S09", "P12-S09-RED-TO-GREEN"):
        gap = Fraction(str(opened.open)) - Fraction(str(previous_close))
        half_gap = float(Fraction(str(previous_close)) + gap / 2)
        if (scored > opened.timestamp or gap < Fraction(str(previous_close)) * Fraction(3, 100)
                or min(bar.low for bar in bars) <= half_gap or current.close <= opened.open):
            return None
        metadata = {"session_open": opened.open, "prior_close": float(previous_close),
                    "gap_halfway": half_gap, "context_failure_level": max(resistance, opened.open)}
        if setup_code == "P12-S09-RED-TO-GREEN":
            # Use two completed regular-session bars. An opening wick or a move
            # through yesterday's close cannot establish a red-to-green recovery.
            dip = bars[-2]
            if dip.timestamp <= opened.timestamp or dip.close >= opened.open or current.open > opened.open:
                return None
            metadata.update(red_close=dip.close, red_completed_at_utc=current.timestamp.isoformat())
        return metadata
    if setup_code == "P12-S10" and isinstance(secondary, SecondaryNewsFact):
        primary_id = primary.evidence_id
        article = secondary.news
        if (not isinstance(article, NewsEvidence) or secondary.parent_evidence_id != primary_id
                or secondary.direction != "LONG" or article.evidence_id == primary_id
                or not all(isinstance(s, str) and s.strip() for s in (
                    primary.duplicate_cluster_id, article.duplicate_cluster_id, secondary.incremental_fact,
                    primary.headline, article.headline))
                or primary.duplicate_cluster_id == article.duplicate_cluster_id):
            return None
        fact = secondary.incremental_fact.strip().casefold()
        old_text = f"{primary.headline} {primary.summary or ''}".casefold()
        new_text = f"{article.headline} {article.summary or ''}".casefold()
        second_time = aware_time(article.published_at)
        second_score = aware_time(secondary.score_assessed_at)
        if (fact in old_text or fact not in new_text or second_time is None or second_score is None
                or not scored < second_time <= second_score <= base[0].timestamp):
            return None
        # Use only price information completed before the second publication.
        initial = [bar for bar in bars if scored <= bar.timestamp
                   and bar.timestamp + timedelta(minutes=1) <= second_time]
        if not initial or not any(bar.close > bar.open and Fraction(str(bar.close)) >=
                                  Fraction(str(previous_close)) * Fraction(103, 100) for bar in initial):
            return None
        return {"primary_evidence_id": primary_id, "secondary_evidence_id": article.evidence_id,
                "secondary_cluster": article.duplicate_cluster_id, "incremental_fact": secondary.incremental_fact,
                "secondary_scored_at_utc": second_score.isoformat(), "context_failure_level": resistance}
    return None
