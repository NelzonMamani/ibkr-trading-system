from datetime import datetime, timedelta, timezone
import pytest
from tools.ross.worker_review import workers, at_decision

T = datetime(2026, 12, 23, 16, 31, 30, tzinfo=timezone.utc)
stock = dict(symbol="XYZ", con_id=42, issuer="Example Inc")


def stamp(s):
    return (T + timedelta(seconds=s)).isoformat()


def batch(lane="float"):
    row = dict(stock, state="UNAVAILABLE", execution_allowed=False, cached_shares={"YAHOO": 10000})
    job = dict(candidates=[stock], rows=[row], lane=lane, offline=False, state="RETURNED",
               execution_allowed=False, connection_epoch=3, requested_utc=stamp(1), received_utc=stamp(5))
    return job, row


def report(*jobs):
    return workers(dict(execution_allowed=False, connection_epoch=3, capture_start_utc=stamp(0),
                        capture_end_utc=stamp(900), external_evidence=jobs))


def test_worker_completion_and_cache_are_distinct():
    job, row = batch()
    a = report(job)
    assert not at_decision(a, stock, T+timedelta(seconds=4))
    assert not at_decision(a, dict(stock, con_id=100), T+timedelta(seconds=6))
    f = at_decision(a, stock, T+timedelta(seconds=6))["float"]
    assert f["age_s"] == 1 and not f["fresh_at_collection"]
    assert f["cached_providers"] == ["YAHOO"] and not f["execution_allowed"]
    row.update(state="CONFLICT", captured_shares={"FINVIZ": 5000},
               observations=[dict(provider="STOCKANALYSIS", shares=8000, requested_utc=stamp(1),
                                  received_utc=stamp(3), status="OK")])
    assert report(job)["rows"][0]["worker_state"] == "CONFLICT"
    assert not at_decision(report(job, job), stock, T+timedelta(seconds=6))


@pytest.mark.parametrize("update", [dict(offline=True), dict(connection_epoch=4),
                                    dict(received_utc=stamp(901)), dict(execution_allowed=True),
                                    dict(candidates=[stock, stock])])
def test_unbound_results_never_supply_evidence(update):
    assert report(dict(batch()[0], **update))["batches"] == {"REJECTED_BATCH": 1}


def test_news_clusters_timing_and_unavailable_batch():
    job, row = batch("news")
    h = dict(duplicate_cluster_id="A", published_at=stamp(-20), first_seen_at=stamp(2),
             fetched_at=stamp(3), assessment=dict(qualified=True))
    row.update(received_utc=stamp(4), state="REVIEW", headlines=[h, h, dict(h, fetched_at=stamp(6))])
    n = report(job)["rows"][0]
    assert n["clusters"] == n["qualified_clusters"] == n["excluded_articles"] == 1
    row["issuer"] = "Other"
    assert not report(job)["rows"]
    job["state"] = "INCOMPLETE_AT_SEAL"
    assert report(job)["batches"] == {"news_INCOMPLETE_AT_SEAL": 1}


def test_offering_warning_survives_syndication_and_invalid_float_is_quarantined():
    j, r = batch("news")
    article = dict(duplicate_cluster_id="X", published_at=stamp(-10), first_seen_at=stamp(2),
                   fetched_at=stamp(3), assessment=dict(qualified=True))
    r.update(received_utc=stamp(4), state="REVIEW", headlines=[article, dict(article, retained_veto=True)])
    f, fr = batch()
    fr["observations"] = [dict(provider="YAHOO", shares=1000, status="OK", http_status=429,
                               requested_utc=stamp(2), received_utc=stamp(3))]
    result = report(j, f)
    assert result["batches"]["REJECTED_BATCH"] == 1
    news, = result["rows"]
    assert news["veto_clusters"] == 1 and news["qualified_clusters"] == 0


def test_repeated_news_not_counted_as_independent_and_cache_disagreement_visible():
    job, row = batch("news")
    h = dict(evidence_id="same", published_at=stamp(-10), first_seen_at=stamp(2), fetched_at=stamp(3))
    row.update(received_utc=stamp(4), headlines=[h], batch=dict(sources_attempted=20, timeout_count=4,
                                                              budget_exhausted=True, cleanup_complete=False))
    f, fr = batch()
    fr.update(state="SINGLE_SOURCE", captured_shares={"FINVIZ": 20000})
    result = report(job, dict(job, received_utc=stamp(6)), f)
    assert result["news_summary"] == dict(sources_attempted=40, timeout_count=8, budget_exhausted=2,
                                          cleanup_incomplete=2, cluster_sightings=2, distinct_contract_clusters=1)
    assert result["rows"][-1]["cache_comparison"]["FINVIZ_vs_YAHOO"]["refresh_review"]
    assert result["rows"][-1]["worker_state"] == "SINGLE_SOURCE"


def test_news_failures_count_once_per_job_and_missing_float_stays_visible():
    job, row = batch("news")
    row.update(received_utc=stamp(4), state="REVIEW", headlines=[],
               batch=dict(source_failures={"Example.org": "HTTP_403:2"}))
    second = dict(stock, symbol="ABC", con_id=88)
    job["candidates"].append(second)
    job["rows"].append(dict(row, **second))
    result = report(job, batch()[0])
    assert result["news_failed_jobs_by_host"] == {"example.org": 1}
    assert result["float_review"][0]["reasons"] == ["MISSING"]
    row["batch"]["source_failures"] = []
    assert report(job)["news_failed_jobs_by_host"] == {}


def test_partial_news_refresh_cannot_erase_veto_or_leak_future_results():
    def update(t, veto=False, empty=False):
        job, row = batch("news")
        job.update(received_utc=stamp(t))
        article = dict(duplicate_cluster_id="A", published_at=stamp(-20), first_seen_at=stamp(2),
                       fetched_at=stamp(3), assessment=dict(qualified=True), retained_veto=veto)
        row.update(received_utc=stamp(t), headlines=[] if empty else [article],
                   batch=dict(budget_exhausted=True))
        return job

    result = report(update(10), update(8, empty=True), update(7, veto=True), update(5))
    def news(t):
        return at_decision(result, stock, T+timedelta(seconds=t))["news"]
    assert not at_decision(result, stock, T+timedelta(seconds=4))
    assert news(5)["qualified_clusters"] == 1
    assert news(8)["review"] == "VETO_REVIEW"
    assert news(10)["qualified_clusters"] == 0
    assert not news(10)["execution_allowed"]
    assert not at_decision(result, dict(stock, con_id=43), T+timedelta(seconds=10))


def test_separate_worker_coverage_by_stage_and_exclude_controls():
    from tools.ross.review_sessions import aggregate
    event = dict(stock, workers_at_decision={}, workers_at_handoff={"news": dict(
        review="VETO_REVIEW", incomplete=True)})
    comparison = dict(stock, workers_at_sim_entry={})
    segment = dict(phase="RTH", build="test", seconds=10, liquidity=dict(clock={}, metrics={}),
                   natural=dict(events=[event]), exits=dict(comparisons=[
                       comparison, dict(comparison, symbol="SPY"), dict(comparison, symbol="QQQ")]))
    totals, = aggregate([segment])
    assert totals["stock_decision_news_unknown"] == 1
    assert totals["stock_handoff_news_veto_review"] == totals["stock_handoff_news_incomplete"] == 1
    assert totals["stock_sim_entry_news_unknown"] == totals["stock_sim_entry_float_missing"] == 1
