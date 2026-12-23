"""Point-in-time P01 research annotations. Never amend selection or trade decisions."""
from collections import Counter
from src.strategies.ross_momentum.focus_bidask import instant
from src.strategies.ross_momentum.observer_enrichment import _identity


def _float(row, received):
    current = dict(row.get("captured_shares", {}))
    statuses = {}
    for item in row.get("observations", []):
        name = item["provider"]
        statuses[name] = item.get("status", "UNKNOWN")
        if item.get("cached") or not item.get("shares"):
            continue
        start, end = instant(item["requested_utc"]), instant(item["received_utc"])
        fmp_snapshot = (name == "FMP" and item.get("as_of") and item.get("page_sha256")
                        and item.get("status") is None)
        if (name in current or not start <= end <= received or (received - start).total_seconds() > 30
                or (not fmp_snapshot and item.get("status") != "OK") or item.get("issue")
                or item.get("http_status") in (401, 403, 429)
                or (item.get("symbol", row["symbol"]), item.get("con_id", row["con_id"])) != _identity(row)):
            raise ValueError("ambiguous observation")
        statuses[name] = "SNAPSHOT" if fmp_snapshot else "OK"
        current[name] = item["shares"]
    if any(type(n) is not int or n <= 0 for n in current.values()):
        raise ValueError("bad float")
    # Cached differences flag a need to refresh. Never count cache as corroboration.
    differences = {}
    for cached, old in row.get("cached_shares", {}).items():
        if type(old) is not int or old <= 0:
            raise ValueError("bad cached shares")
        for provider, new in current.items():
            lo, hi = sorted((old, new))
            differences[f"{provider}_vs_{cached}"] = dict(
                delta_shares=new-old, refresh_review=hi*100 > lo*102 or lo <= 20_000_000 < hi)
    return dict(worker_state=row["state"], fresh_at_collection=current, cache_comparison=differences,
                cached_providers=sorted(row.get("cached_shares", {})), provider_status=statuses)


def _news(row, received):
    batch = row.get("batch", {})
    seen, qualified, vetoes = set(), set(), set()
    rejected = 0
    for article in row.get("headlines", []):
        key = article.get("duplicate_cluster_id") or article.get("evidence_id")
        stamps = [article.get(k) for k in ("published_at", "first_seen_at", "fetched_at")]
        if (not key or not all(stamps) or any(instant(t) > received for t in stamps)
                or instant(stamps[0]) > min(map(instant, stamps[1:]))):
            rejected += 1
            continue
        seen.add(key)
        if article.get("retained_veto") is True:
            vetoes.add(key)
        if article.get("assessment", {}).get("qualified") is True:
            qualified.add(key)
    return dict(worker_state=row["state"], provider_status=batch.get("provider_status"),
                issuer=row["issuer"], veto_ids=sorted(vetoes), qualified_ids=sorted(qualified - vetoes),
                incomplete=(batch.get("budget_exhausted") is True or batch.get("cleanup_complete") is False
                            or bool(batch.get("source_failures")) or row["state"] == "UNAVAILABLE"),
                attempted=batch.get("sources_attempted"), timeouts=batch.get("timeout_count"),
                cluster_keys=sorted(seen), clusters=len(seen), qualified_clusters=len(qualified - vetoes), veto_clusters=len(vetoes),
                excluded_articles=rejected)


def workers(meta):
    """Bind the entire returned batch before exposing any candidate. Preserve errors separately."""
    counts, rows = Counter(), []
    news = Counter()
    failed_jobs = Counter()
    seen = set()
    for job in meta.get("external_evidence") or []:
        try:
            lane = job.get("lane")
            if (lane not in ("float", "news") or job.get("offline") is not False
                    or job.get("execution_allowed") is not False or meta.get("execution_allowed") is not False
                    or not meta.get("connection_epoch") or job.get("connection_epoch") != meta["connection_epoch"]):
                raise ValueError("unbound batch")
            if job["state"] != "RETURNED":
                counts[lane + "_" + job["state"]] += 1
                continue
            start, end = instant(job["requested_utc"]), instant(job["received_utc"])
            if not instant(meta["capture_start_utc"]) <= start <= end <= instant(meta["capture_end_utc"]):
                raise ValueError("outside capture")
            expected = {_identity(c): c for c in job["candidates"]}
            actual = {_identity(r): r for r in job["rows"]}
            if (None in expected or not expected or expected.keys() != actual.keys()
                    or len(expected) != len(job["candidates"]) or len(actual) != len(job["rows"])):
                raise ValueError("mismatched worker result")
            batch = []
            for key, row in actual.items():
                if row.get("execution_allowed") is not False:
                    raise ValueError("unsafe result")
                if lane == "news" and (not start <= instant(row["received_utc"]) <= end
                        or not row.get("issuer") or row["issuer"] != expected[key]["issuer"].strip()):
                    raise ValueError("unbound news")
                details = _float(row, end) if lane == "float" else _news(row, instant(row["received_utc"]))
                batch.append(dict(symbol=key[0], con_id=key[1], lane=lane,
                                  available_utc=end.isoformat(), execution_allowed=False, **details))
            if lane == "news":
                # Provider diagnostics repeat on each candidate. Charge once per job.
                diagnostics = [r.get("batch", {}) for r in actual.values()]
                if any(b != diagnostics[0] for b in diagnostics):
                    raise ValueError("inconsistent news batch")
                b = diagnostics[0]
                stats = {k: b.get(k) for k in ("sources_attempted", "timeout_count")}
                if any(n is not None and (type(n) is not int or n < 0) for n in stats.values()):
                    raise ValueError("invalid counts")
                failures = b.get("source_failures", {})
                if not isinstance(failures, dict) or any(
                        not isinstance(host, str) or not host.strip() for host in failures):
                    raise ValueError("invalid failure diagnostics")
                failed_jobs.update({host.strip().lower() for host in failures})
                for k, n in stats.items():
                    if n is not None:
                        news[k] += n
                news["budget_exhausted"] += int(b.get("budget_exhausted") is True)
                news["cleanup_incomplete"] += int(b.get("cleanup_complete") is False)
                for record in batch:
                    for cluster in record.pop("cluster_keys"):
                        seen.add((record["symbol"], record["con_id"], cluster))
                        news["cluster_sightings"] += 1
            rows.extend(batch)
            counts[lane + "_RETURNED"] += 1
        except (AttributeError, TypeError, KeyError, ValueError, OverflowError):
            counts["REJECTED_BATCH"] += 1
    # Keep timestamps so a later success cannot erase an earlier coverage gap.
    reviews = []
    for row in rows:
        if row["lane"] != "float":
            continue
        reasons = []
        if not row["fresh_at_collection"]:
            reasons.append("MISSING")
        elif len(row["fresh_at_collection"]) == 1:
            reasons.append("SINGLE_SOURCE")
        if row["worker_state"] == "CONFLICT":
            reasons.append("CONFLICT")
        if any(d["refresh_review"] for d in row["cache_comparison"].values()):
            reasons.append("CACHE_DISAGREEMENT")
        if reasons:
            reviews.append(dict(symbol=row["symbol"], con_id=row["con_id"],
                                available_utc=row["available_utc"], reasons=reasons))
    return dict(float_review=reviews, news_failed_jobs_by_host=dict(failed_jobs.most_common()),
                execution_allowed=False, batches=dict(counts), rows=rows,
                news_summary=dict(news, distinct_contract_clusters=len(seen)))


def at_decision(report, event, at):
    latest = {}
    if _identity(event) is None:
        return {}
    for row in report["rows"]:
        when = instant(row["available_utc"])
        if _identity(row) != _identity(event) or when > at:
            continue
        lane = row["lane"]
        if lane not in latest or when > latest[lane][0]:
            latest[lane] = when, row
        elif when == latest[lane][0]:
            latest[lane] = when, None
    result = {k: dict(row, age_s=(at-when).total_seconds()) for k, (when, row) in latest.items() if row}

    # Preserve adverse evidence across partial refreshes in this recording only.
    if "news" in result:
        news = result["news"]
        history = [r for r in report["rows"] if r["lane"] == "news"
                   and _identity(r) == _identity(event) and instant(r["available_utc"]) <= at]
        if any(r["issuer"] != news["issuer"] for r in history):
            del result["news"]
        else:
            veto = {key for r in history for key in r["veto_ids"]}
            news["prior_or_current_veto_count"] = len(veto)
            news["qualified_ids"] = sorted(set(news["qualified_ids"]) - veto)
            news["qualified_clusters"] = len(news["qualified_ids"])
            news["review"] = ("VETO_REVIEW" if veto else
                              "QUALIFIED_REVIEW" if news["qualified_ids"] else
                              "UNKNOWN_COVERAGE" if news["incomplete"] else "NO_QUALIFIED_EVIDENCE")
    return result
