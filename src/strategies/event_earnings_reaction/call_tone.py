"""Earnings-call language proxies from comparable completed management remarks.

The feed supplies English prepared remarks and management answers only, with
operator boilerplate and analyst questions excluded. A frozen dictionary is a
counting rule, not a reconstruction of residual tone from an academic study.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
from re import findall, fullmatch
from statistics import median


METHODS = frozenset({"CALL_PREPARED_TONE_SHIFT", "CALL_QA_INCREMENTAL_TONE",
                     "CALL_QA_REVERSAL"})


@dataclass(frozen=True)
class ToneLexicon:
    positive: frozenset[str]
    negative: frozenset[str]
    frozen_at: datetime
    source: str


@dataclass(frozen=True)
class CallRecord:
    symbol: str
    con_id: int
    event_id: str
    fiscal_year: int
    fiscal_quarter: int
    release_at: datetime
    finished_at: datetime
    published_at: datetime
    observed_at: datetime
    source: str
    prepared_management_text: str
    management_answers_text: str
    complete: bool
    language: str = "en"


@dataclass(frozen=True)
class CallPanel:
    lexicon: ToneLexicon
    prior: tuple[CallRecord, ...]
    current: CallRecord


def _aware(t):
    return isinstance(t, datetime) and t.utcoffset() is not None


def _score(text, lexicon):
    if not isinstance(text, str):
        return None
    words = findall(r"[a-z]+", text.lower())
    if len(words) < 50:
        return None
    return sum((w in lexicon.positive) - (w in lexicon.negative) for w in words) / len(words)


def _signed(value):
    if value >= .02:
        return 1
    return -1 if value <= -.02 else 0


def classify_call(method, panel, *, symbol, con_id, event_id, release_at, as_of):
    """Thresholds are project choices; a finished, published call is required."""
    if (method not in METHODS or not isinstance(panel, CallPanel) or not _aware(as_of)
            or not _aware(release_at) or not isinstance(symbol, str) or not symbol.strip()
            or type(con_id) is not int or con_id <= 0 or not isinstance(event_id, str)
            or not event_id.strip() or not isinstance(panel.prior, tuple) or len(panel.prior) != 4):
        return None
    lex = panel.lexicon
    if (not isinstance(lex, ToneLexicon) or not _aware(lex.frozen_at)
            or not isinstance(lex.source, str) or not lex.source.strip()
            or any(not isinstance(s, frozenset) or not s for s in (lex.positive, lex.negative))
            or lex.negative & lex.positive or any(not isinstance(w, str) or not fullmatch('[a-z]+',w)
                                                  for w in lex.positive | lex.negative)):
        return None
    rows = panel.prior + (panel.current,)
    scores = []
    last_quarter = None
    prior_seen = None
    ids = set()
    for r in rows:
        if (not isinstance(r, CallRecord) or not isinstance(r.source, str) or not r.source.strip()
                or r.complete is not True or r.language != 'en' or r.symbol != symbol
                or type(r.con_id) is not int or r.con_id != con_id or type(r.fiscal_year) is not int
                or type(r.fiscal_quarter) is not int or not 1 <= r.fiscal_quarter <= 4
                or not isinstance(r.event_id,str) or not r.event_id.strip() or r.event_id in ids
                or not all(_aware(t) for t in (r.release_at,r.finished_at,r.published_at,r.observed_at))
                or not lex.frozen_at < r.release_at <= r.finished_at <= r.published_at <= r.observed_at <= as_of
                or prior_seen is not None and prior_seen >= r.release_at):
            return None
        quarter = 4*r.fiscal_year + r.fiscal_quarter
        if last_quarter is not None and quarter != last_quarter+1:
            return None
        last_quarter, prior_seen = quarter, r.observed_at
        ids.add(r.event_id)
        p, q = _score(r.prepared_management_text, lex), _score(r.management_answers_text, lex)
        if p is None or q is None:
            return None
        scores.append((p, q))
    current = rows[-1]
    if (current.event_id != event_id or current.release_at != release_at
            or as_of-current.release_at > timedelta(days=7)):
        return None
    p, q = scores[-1]
    prepared_shift = _signed(p - median(a for a, _ in scores[:-1]))
    qa_shift = _signed(q - median(b for _, b in scores[:-1]))
    if method == 'CALL_PREPARED_TONE_SHIFT':
        signal = prepared_shift
    elif method == 'CALL_QA_INCREMENTAL_TONE':
        incremental = _signed((q-p)-median(b-a for a,b in scores[:-1]))
        signal = qa_shift if qa_shift == incremental else 0
    else:
        signal = qa_shift if prepared_shift == -qa_shift else 0
    return {1: 'BULLISH', -1: 'BEARISH'}.get(signal)
