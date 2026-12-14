from src.scanner.scanner_runner import _seed_watchlist_from_prep


def test_prep_benchmarks_never_displace_ross_stock_or_mutate_artifact():
    prep = {"SPY": {}, "QQQ": {}, "GNLN": {}}
    rows, seeded, excluded = _seed_watchlist_from_prep(
        session_label="PRE", watchlist_contexts=[], context_by_symbol={},
        candidates=[], drop_ledger={}, watchlist_limit=1, prep_candidates=prep,
    )
    assert [row["symbol"] for row in rows] == ["GNLN"]
    assert rows[0]["live_confirmation_pending"]
    assert (seeded, excluded) == (1, 2)
    assert prep == {"SPY": {}, "QQQ": {}, "GNLN": {}}


def test_prep_respects_etf_classification_from_each_source():
    contexts = {"FOO": {"symbol": "FOO", "instrument_type": "ETF"}}
    result = _seed_watchlist_from_prep(
        session_label="PRE", watchlist_contexts=[], context_by_symbol=contexts,
        candidates=[], drop_ledger={"BAR": "DROP_ETF_EXCLUDED"}, watchlist_limit=15,
        prep_candidates={"FOO": {}, "BAR": {}, "BAZ": {"instrument_type": "etf"}},
    )
    assert result == ([], 0, 3)
    assert "prep_seeded" not in contexts["FOO"]
