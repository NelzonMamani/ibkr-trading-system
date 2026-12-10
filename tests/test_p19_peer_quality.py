from dataclasses import replace
from datetime import date, datetime, timezone
import pytest
from src.strategies.long_horizon_quality_compounder.peer_quality import METHODS, PeerFirm, PeerUniverse, PeerYear, peer_quality_select


def stamp(year,month=3):
    return datetime(year,month,1,tzinfo=timezone.utc)


def cohort():
    firms=[]
    for i in range(1,6):
        rows = tuple(PeerYear(100+i,date(2019+j,12,31),stamp(2020+j), f'A{i}-{j}',
                        60/i,120,5*i, (1.1**j if i==1 else 1+(j%2)*i*.25),
                        40+(6-i)*4*j,180,cash=20,liabilities=60) for j in range(6))
        firms.append(PeerFirm(i,100+i,'Tech',rows))
    return PeerUniverse('Tech',stamp(2025),stamp(2025),frozenset(range(1,6)),tuple(firms))


def selects(method,u, con=1, cik=101):
    return peer_quality_select(method,u,con_id=con,cik=cik,as_of=stamp(2025,5))


@pytest.mark.parametrize('method', sorted(METHODS))
def test_unique_positive_leader_and_identity(method):
    u=cohort()
    assert selects(method,u)
    assert not selects(method,u,2,102)
    assert not selects(method,u,1,102)
    assert not selects(method,replace(u,known_at=stamp(2026)))
    assert not selects(method,replace(u,firms=u.firms[:-1]))


@pytest.mark.parametrize('method', sorted(METHODS))
def test_late_filing_and_tie(method):
    u=cohort()
    f=u.firms[0]
    late=replace(f.filings[-1],available_at=stamp(2026))
    assert not selects(method,replace(u,firms=(replace(f,filings=f.filings[-2:-1]+(late,)),*u.firms[1:])))
    twin=replace(u.firms[1],filings=tuple(replace(r,cik=102,accession=r.accession+'b') for r in f.filings))
    assert not selects(method,replace(u,firms=(f,twin,*u.firms[2:])))


def test_later_restatement_cannot_change_past_and_mixed_sector_veto():
    u=cohort()
    f=u.firms[0]
    revised=replace(f.filings[-1],accession='revision',net_income=-200,available_at=stamp(2026))
    augmented=replace(f,filings=f.filings+(revised,))
    assert selects('MSCI_INSPIRED_QUALITY',replace(u,firms=(augmented,*u.firms[1:])))
    assert not selects('QMJ_INSPIRED_QUALITY',replace(u,firms=(replace(f,sector='Banks'),*u.firms[1:])))


def test_balance_sheet_accruals_rank_independently_of_eps_stability():
    u = cohort()
    revised = []
    for i, firm in enumerate(u.firms):
        # Identical latest ROE and leverage. Firm 4 earns the top accrual rank.
        rows = [replace(r, net_income=50, debt=25, liabilities=60) for r in firm.filings]
        rows[-1] = replace(rows[-1], cash=80 if i == 3 else 20)
        revised.append(replace(firm, filings=tuple(rows)))
    u = replace(u, firms=tuple(revised))
    assert selects('SP_INSPIRED_QUALITY', u,4,104)
    assert not selects('SP_INSPIRED_QUALITY', u)
    assert selects('MSCI_INSPIRED_QUALITY', u)
    missing = replace(revised[3],filings=(*revised[3].filings[:-1],replace(revised[3].filings[-1], cash=None)))
    assert not selects('SP_INSPIRED_QUALITY', replace(u,firms=(*revised[:3],missing,revised[4])),4,104)
