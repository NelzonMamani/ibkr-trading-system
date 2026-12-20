"""Synthetic P01 review receipts. No provider access."""
from hashlib import sha256

from tools.ross_p01_observer_replay import corroborated_context


def test_observer_context_bound_to_contract_and_freeze():
    start = "2026-12-21T14:30:00+00:00"
    end = "2026-12-21T14:30:01+00:00"
    stock = dict(symbol="ACME", con_id=5)
    receipt = dict(stock, frozen_utc=end)
    rows = [dict(stock, requested_utc=start, received_utc=end, provider=p, shares=1000000,
                 display="1M", page_sha256="1"*64) for p in ("FINVIZ", "STOCKANALYSIS")]
    meta = dict(capture_start_utc=start, float_receipts=rows)
    issuer = dict(name="Acme Inc", received_utc=end)

    def headline(title):
        return dict(provider="TEST", published_raw=start, received_utc=end, headline=title,
                    headline_sha256=sha256(title.encode()).hexdigest(), article_sha256="2"*64)

    def context(kind, request, value):
        return dict(stock, kind=kind, request_id=request, requested_utc=start, ended_utc=end,
                    state="COMPLETE", items=[value])

    news = context("news", 2, headline("Acme wins contract"))
    contexts = [context("issuer", 1, issuer), news]
    item = dict(receipt_ids=dict(issuer=1, news=2), float_shares=1000000,
                catalyst=dict(issuer="Acme Inc", article_ids=["2"*64]))
    assert corroborated_context(meta, receipt, item, contexts)
    assert not corroborated_context(meta, dict(receipt, con_id=6), item, contexts)
    assert not corroborated_context(meta, dict(receipt, frozen_utc=start), item, contexts)
    assert not corroborated_context(meta, receipt, item, contexts + [news])
    assert not corroborated_context(meta, receipt, dict(item, float_shares=2000000), contexts)
    news["items"].append(headline("Acme offering"))
    assert not corroborated_context(meta, receipt, item, contexts)
    news["items"].pop()
    rows[1]["display"] = "3M"
    assert not corroborated_context(meta, receipt, item, contexts)
