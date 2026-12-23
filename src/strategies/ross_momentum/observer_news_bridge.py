"""Read-only P01 RSS and issuer-event evidence worker. No broker or order interface."""
import argparse
import contextlib
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
import re
import sys


def _broker_links(articles, at):
    """Only fresh immutable broker IDs may annotate an RSS title, never qualify it."""
    from .observation_selection import _fresh_publication

    signatures, conflicts, valid = {}, set(), set()
    for article in articles:
        if not isinstance(article, dict):
            continue
        key = article.get("article_sha256")
        if not isinstance(key, str) or not re.fullmatch("[a-f0-9]{64}", key):
            continue
        signature = tuple(article.get(k) for k in
                          ("provider", "headline", "headline_sha256", "published_raw"))
        if signatures.setdefault(key, signature) != signature:
            conflicts.add(key)
        provider, title, digest, _ = signature
        if (not isinstance(provider, str) or not provider.strip()
                or not isinstance(title, str) or not title.strip()
                or sha256(title.encode("utf-8", errors="replace")).hexdigest() != digest):
            continue
        try:
            if _fresh_publication(article, at):
                valid.add(key)
        except KeyError:
            # The research interpreter may lack the New York timezone database.
            continue
    return dict(eligible_ids=sorted(valid - conflicts), conflicting_ids=sorted(conflicts),
                distinct_ids=len(signatures))


def _headline_route(title):
    """Route a broker title for review without replacing issuer-event policy."""
    from html import unescape
    body = re.sub(r"^\{[^}]{1,120}\}\s*\*?\s*", "", unescape(title).strip())
    body = " ".join(body.casefold().split())
    if re.search(r"\b(?:paused due to volatility|halted due to|trading (?:halted|resumed)|resumed trading)\b", body):
        return "MARKET_STATUS"
    if re.search(r"\s-\d+-$", body):
        return "CONTINUATION_FRAGMENT"
    if re.search(r"\b(?:law firm|class action|securities law violations|investors have opportunity)\b", body):
        return "LEGAL_REVIEW"
    if re.search(r"\b(?:stocks to watch|insider review|afternoon report|price target|"
                 r"initiated at|is maintained at|inst holders|shares continue sliding|rises after)\b", body):
        return "MARKET_COMMENTARY"
    # An offering moratorium, repurchase or an issuance warrants manual review.
    # None proves dilution, a changed float or its direction.
    if re.search(r"\b(?:equity offerings?|unregistered equity sales|issuance of shares|"
                 r"share repurchase|issue common equity|reverse (?:stock )?split|"
                 r"registered direct offering|public offering)\b", body):
        return "CAPITAL_STRUCTURE_REVIEW"
    if re.search(r"\b(?:files 8-?k|regain(?:s|ed) compliance|signs? definitive agreement|"
                 r"selected for award|contract ceiling|strategic (?:partnership|cooperation)|"
                 r"enters? into (?:a |an )?(?:distribution|licensing|supply) agreement|"
                 r"(?:issuance of|granted) .{0,60}patent|"
                 r"to acquire|financial results|reports (?:revenue|record|cumulative)|"
                 r"submission completed|completed nda submission|launches|"
                 r"approve business combination|announces expansion|closes .{1,50} deal)\b", body):
        return "CORPORATE_REVIEW"
    return "UNRESOLVED"


def broker_triage(articles, at):
    """One research row per broker ID in the supplied point-in-time candidate batch."""
    articles = list(articles)
    links = _broker_links(articles, at)
    conflict = set(links["conflicting_ids"])
    eligible = set(links["eligible_ids"])
    rows = {}
    for article in articles:
        if not isinstance(article, dict):
            continue
        key = article.get("article_sha256")
        if not isinstance(key, str) or not re.fullmatch("[a-f0-9]{64}", key) or key in rows:
            continue
        title = article.get("headline")
        intact = (isinstance(title, str) and bool(title.strip()) and
                  sha256(title.encode("utf-8", errors="replace")).hexdigest() == article.get("headline_sha256"))
        if key in conflict:
            route, status = "UNRESOLVED", "CONFLICT"
        elif not intact:
            route, status = "UNRESOLVED", "INVALID_TITLE"
        else:
            route = _headline_route(title)
            status = "LINK_ELIGIBLE" if key in eligible else "UNVERIFIED_OR_STALE"
        rows[key] = dict(route=route, evidence_state=status, qualified=False, execution_allowed=False)
    links["triage_by_id"] = rows
    return links


def collect(candidates, *, network_allowed=True):
    """Collect one bounded batch. The caller owns the outer process deadline."""
    from src.news.batch_rss_adapter import (
        BatchRssNewsIntelligenceProvider, OPERATIONAL_SCHEDULING_CONTRACT,
    )
    from src.news.issuer_rss_queries import OPERATIONAL_GROUPS
    from src.news.news_intelligence_contract import NewsCandidate, NewsRequest, RetrievalPolicy
    from src.news.news_intelligence_service import CanonicalNewsIntelligenceService
    from src.news.rss_lifecycle import RssFetchLifecycle
    from src.strategies.ross_momentum.policy.catalyst_policy import (
        ISSUER_EVENT_MAX_AGE_SECONDS, ROSS_ISSUER_EVENT_PROFILE, assess_issuer_event,
        classify_headline, detect_dilution, retained_veto, select_qualification_evidence, unresolved_issuer_news,
    )

    if type(network_allowed) is not bool or not isinstance(candidates, list) or len(candidates) > 50:
        raise ValueError("Expected up to 50 candidates and boolean network flag")
    batch = []
    symbols, contracts = set(), set()
    for row in candidates:
        symbol = str(row.get("symbol") or "").strip().upper()
        contract, rank, issuer = row.get("con_id"), row.get("rank"), row.get("issuer")
        priority = row.get("query_priority", rank)
        if (priority is not None and (type(priority) is not int or priority <= 0)):
            raise ValueError("Invalid query priority")
        if (not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,14}", symbol)
                or type(contract) is not int or contract <= 0
                or symbol in symbols or contract in contracts
                or (rank is not None and (type(rank) is not int or rank <= 0))
                or (issuer is not None and (not isinstance(issuer, str)
                    or len(issuer) > 160 or not issuer.isprintable()))):
            raise ValueError("Invalid or ambiguous candidate")
        symbols.add(symbol)
        contracts.add(contract)
        batch.append(NewsCandidate(symbol=symbol, company_name=(issuer or "").strip() or None,
                                   priority_rank=priority, metadata={"con_id": contract}))
    if not batch:
        return []
    request = NewsRequest(
        strategy_id="ross_momentum", lookback_seconds=21600,
        freshness_seconds=ISSUER_EVENT_MAX_AGE_SECONDS, include_generic_news=True,
        need_heat=True, need_velocity=True, need_reliability=True, max_evidence_per_symbol=6,
        audit_reason="ross_readonly_observer_news",
        metadata={"qualification_profile": ROSS_ISSUER_EVENT_PROFILE, "presentation_limit": 5,
                  "retention_selector": select_qualification_evidence,
                  "fallback_resolver": unresolved_issuer_news},
    )
    policy = RetrievalPolicy(
        source_groups=OPERATIONAL_GROUPS, provider_groups=("rss_batch",),
        allow_cache_read=False, allow_cache_write=False, network_allowed=network_allowed,
        refresh_mode="force_refresh" if network_allowed else "disabled",
        total_budget_seconds=8, tier_budgets={"fast": 5.2, "extended": 2.8},
        extended_reserve_fraction=.35, request_timeout_seconds=3,
        fallback_mode="unresolved_only",
        metadata={"ross_issuer_query": True, "require_compatible_acquisition": True,
                  "query_limit": 4, "qualification_profile": ROSS_ISSUER_EVENT_PROFILE,
                  "operational_scheduling_contract": OPERATIONAL_SCHEDULING_CONTRACT},
    )
    lifecycle = RssFetchLifecycle()
    service = CanonicalNewsIntelligenceService(
        retrieval_provider=BatchRssNewsIntelligenceProvider(lifecycle=lifecycle))
    try:
        result = service.get_news(tuple(batch), request, policy)
    finally:
        cleanup = lifecycle.wait_for_cleanup(1)
    reviewed = datetime.now(timezone.utc)
    received = reviewed.isoformat()
    diagnostics = result.diagnostics
    rows = []
    for candidate, original in zip(batch, candidates):
        symbol = candidate.normalized_symbol
        headlines = []
        for item in result.evidence_for_symbol(symbol):
            record = {key: getattr(item, key) for key in (
                "headline", "evidence_id", "original_source", "observed_source", "provider",
                "source_domain", "url", "source_group", "source_tier", "duplicate_cluster_id",
                "publication_count", "independent_source_count",
            )}
            for key in ("published_at", "first_seen_at", "fetched_at"):
                stamp = getattr(item, key)
                record[key] = stamp.isoformat() if stamp else None
            record["assessment"] = assess_issuer_event(symbol, item, result.candidates, request=request)
            record["retained_veto"] = retained_veto(item)
            headlines.append(record)
        # Broker titles alone establish neither publication time nor issuer attribution.
        ibkr_events = []
        articles = original.get("ibkr_headlines") or ()
        links = broker_triage(articles, reviewed)
        for article in articles:
            if not isinstance(article, dict) or not isinstance(article.get("headline"), str):
                continue
            title = article["headline"]
            ibkr_events.append({
                **{key: article.get(key) for key in (
                    "headline", "article_sha256", "provider", "published_raw", "received_utc")},
                "catalyst_type": classify_headline(title),
                "dilution_or_offering": detect_dilution(title),
                "qualified": False, "reason": "title_only",
            })
        summary = result.summary_for_symbol(symbol)
        state = "REVIEW" if headlines else "UNKNOWN"
        if not network_allowed:
            state = "OFFLINE"
        elif diagnostics.unavailable:
            state = "UNAVAILABLE"
        rows.append({
            "symbol": symbol, "con_id": candidate.metadata["con_id"], "issuer": candidate.company_name,
            "rank": original.get("rank"), "query_priority": candidate.priority_rank, "received_utc": received, "state": state,
            "headlines": headlines, "ibkr_events": ibkr_events, "execution_allowed": False,
            "ibkr_link_review": links,
            "retrieval_status": summary.retrieval_status if summary else diagnostics.retrieval_status,
            "batch": {
                "provider_status": diagnostics.provider_status,
                "sources_attempted": diagnostics.sources_attempted_count,
                "source_groups": list(diagnostics.source_groups_queried),
                "source_failures": dict(diagnostics.source_failures),
                "budget_exhausted": diagnostics.budget_exhausted,
                "timeout_count": diagnostics.timeout_count,
                "cleanup_complete": cleanup.get("cleanup_complete"),
            },
        })
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    with open(os.devnull, "w") as sink, contextlib.redirect_stdout(sink):
        output = collect(json.load(sys.stdin), network_allowed=not args.offline)
    print(json.dumps(output, allow_nan=False))
