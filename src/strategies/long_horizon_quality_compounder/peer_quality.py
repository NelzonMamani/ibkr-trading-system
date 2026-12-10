"""Research-only long sector peer comparisons over a declared point-in-time cohort.

MSCI-inspired: midranks of ROE, inverse leverage and inverse EPS-growth variability.
QMJ-inspired: equal weight to gross profitability, five-year improvement in gross
profitability and inverse leverage. Neither reproduces index construction, portfolio
weights, short legs, or the full published QMJ descriptors.
"""
from dataclasses import dataclass
from datetime import date, datetime
from itertools import groupby
from math import isfinite
from statistics import pstdev

METHODS = frozenset({"MSCI_INSPIRED_QUALITY", "QMJ_INSPIRED_QUALITY", "SP_INSPIRED_QUALITY"})


@dataclass(frozen=True)
class PeerYear:
    cik: int
    end: date
    available_at: datetime
    accession: str
    net_income: float
    equity: float
    debt: float
    eps: float
    gross_profit: float
    assets: float
    cash: float | None = None
    liabilities: float | None = None


@dataclass(frozen=True)
class PeerFirm:
    con_id: int
    cik: int
    sector: str
    filings: tuple[PeerYear, ...]
    currency: str = "USD"


@dataclass(frozen=True)
class PeerUniverse:
    sector: str
    effective_at: datetime
    known_at: datetime
    members: frozenset[int]
    firms: tuple[PeerFirm, ...]


def _aware(value):
    return isinstance(value, datetime) and value.utcoffset() is not None


def _metrics(method, firm, as_of):
    years = {}
    seen_accessions = set()
    for filing in firm.filings:
        if not isinstance(filing, PeerYear) or not _aware(filing.available_at):
            return None
        if filing.available_at > as_of:
            continue
        if (type(filing.cik) is not int or filing.cik != firm.cik
                or type(filing.end) is not date or filing.available_at.date() <= filing.end
                or not isinstance(filing.accession, str) or not filing.accession.strip()
                or filing.accession in seen_accessions):
            return None
        seen_accessions.add(filing.accession)
        existing = years.get(filing.end)
        if existing and existing.available_at == filing.available_at:
            return None
        if existing is None or existing.available_at < filing.available_at:
            years[filing.end] = filing
    needed = 2 if method == "SP_INSPIRED_QUALITY" else 6
    rows = [years[k] for k in sorted(years)[-needed:]]
    if (len(rows) != needed or (as_of.date()-rows[-1].end).days > 550
            or any(not 350 <= (b.end-a.end).days <= 380 for a,b in zip(rows, rows[1:]))):
        return None
    latest, first = rows[-1], rows[0]
    required = [latest.debt, latest.equity]
    if method == "MSCI_INSPIRED_QUALITY":
        required += [latest.net_income] + [r.eps for r in rows]
    elif method == "SP_INSPIRED_QUALITY":
        required += [latest.net_income]
        for row in rows:
            required.extend((row.assets, row.cash, row.debt, row.liabilities))
    else:
        required += [latest.assets, first.assets, first.gross_profit, latest.gross_profit]
    if (any(type(v) not in (int,float) or not isfinite(v) for v in required)
            or latest.debt < 0 or latest.equity <= 0):
        return None
    leverage = -latest.debt/latest.equity
    if method == "MSCI_INSPIRED_QUALITY":
        if any(r.eps <= 0 for r in rows[:-1]):
            return None
        growth = [b.eps/a.eps - 1 for a,b in zip(rows, rows[1:])]
        if not all(map(isfinite,growth)):
            return None
        return latest.net_income/latest.equity, leverage, -pstdev(growth)
    if method == "SP_INSPIRED_QUALITY":
        if any(r.assets <= 0 or r.cash < 0 or r.cash > r.assets or r.debt < 0
               or r.liabilities < r.debt for r in rows):
            return None
        noa = [r.assets + r.debt - r.cash - r.liabilities for r in rows]
        accruals = (noa[-1] - noa[0]) / (latest.assets / 2 + first.assets / 2)
        return latest.net_income / latest.equity, leverage, -accruals
    if min(latest.assets,first.assets) <= 0:
        return None
    return latest.gross_profit/latest.assets, (latest.gross_profit-first.gross_profit)/first.assets, leverage


def peer_quality_select(method, peer_snapshot, *, con_id, cik, as_of):
    """Select a unique positive-profitability leader from at least five eligible peers."""
    u = peer_snapshot
    if (method not in METHODS or not isinstance(u, PeerUniverse) or not _aware(as_of)
            or not _aware(u.known_at) or not _aware(u.effective_at)
            or max(u.known_at, u.effective_at) > as_of or not isinstance(u.sector, str)
            or not u.sector.strip() or type(con_id) is not int or type(cik) is not int
            or not isinstance(u.members, frozenset) or len(u.members) < 5
            or any(type(i) is not int or i <= 0 for i in u.members)
            or not isinstance(u.firms, tuple) or len(u.firms) != len(u.members)):
        return False
    metrics, identities = {}, set()
    for firm in u.firms:
        if (not isinstance(firm, PeerFirm) or type(firm.con_id) is not int
                or firm.con_id not in u.members or firm.con_id in metrics or firm.currency != "USD"
                or type(firm.cik) is not int or firm.cik <= 0 or firm.cik in identities
                or not isinstance(firm.filings,tuple) or firm.sector != u.sector
                or (firm.con_id == con_id and firm.cik != cik)):
            return False
        identities.add(firm.cik)
        values = _metrics(method, firm, as_of)
        if values is None or not all(map(isfinite, values)):
            return False
        metrics[firm.con_id] = values
    if con_id not in metrics or metrics[con_id][0] <= 0:
        return False
    # Twice the midrank across each factor; ties get the same contribution.
    scores = dict.fromkeys(metrics, 0)
    for column in range(3):
        ordered = sorted(metrics, key=lambda member: metrics[member][column])
        offset = 0
        for _, group in groupby(ordered, key=lambda member: metrics[member][column]):
            tied = list(group)
            rank = 2 * offset + len(tied) + 1
            for member in tied:
                scores[member] += rank
            offset += len(tied)
    return all(scores[con_id] > score for key,score in scores.items() if key != con_id)


def peer_matches_statements(method, snapshot, statements, *, con_id, cik, as_of):
    """Bind the target's ranking data to the same versions and facts used for entry.

    Call after peer_quality_select and validated_years have accepted both inputs.
    """
    firm = next((f for f in snapshot.firms if (f.con_id, f.cik) == (con_id, cik)), None)
    if firm is None or method not in METHODS:
        return False
    peer_rows = {}
    for year in sorted(firm.filings, key=lambda x: x.available_at):
        if year.available_at <= as_of:
            peer_rows[year.end] = year
    accepted = {}
    for row in sorted(statements, key=lambda x: x.known_at):
        if row.issuer_cik == cik and row.known_at <= as_of:
            accepted[row.period_end] = row
    n = 2 if method == 'SP_INSPIRED_QUALITY' else 6
    periods = sorted(peer_rows)[-n:]
    if len(periods) != n or periods != sorted(accepted)[-n:]:
        return False
    last = periods[-1]
    for end in periods:
        peer = peer_rows[end]
        filing = accepted[end]
        if (peer.accession, peer.available_at) != (filing.accession, filing.known_at):
            return False
        facts = dict(filing.facts)
        expected = {}
        if end == last:
            expected.update(book_equity=peer.equity, total_debt=peer.debt)
        if method == 'MSCI_INSPIRED_QUALITY':
            expected['diluted_eps'] = peer.eps
        if method in ('SP_INSPIRED_QUALITY','MSCI_INSPIRED_QUALITY') and end == last:
            expected['net_income'] = peer.net_income
        if method == 'SP_INSPIRED_QUALITY':
            expected.update(total_assets=peer.assets,total_debt=peer.debt,
                            cash=peer.cash,total_liabilities=peer.liabilities)
        if method == 'QMJ_INSPIRED_QUALITY' and end in (periods[0],last):
            expected.update(total_assets=peer.assets,gross_profit=peer.gross_profit)
        if any(facts.get(key) != value for key,value in expected.items()):
            return False
    return True
