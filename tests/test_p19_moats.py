from datetime import date, datetime, timezone, timedelta
from dataclasses import replace
import pytest
from src.strategies.long_horizon_quality_compounder.moats import CapitalHurdle, MoatObservation, qualified_moat

NOW = datetime(2026, 6, 1, tzinfo=timezone.utc)
YEARS = [{"invested_capital":100., "nopat":17.}] * 4
HURDLE = CapitalHurdle(123, NOW, "analyst cost-of-capital model v1", .10)


@pytest.mark.parametrize("method,values", [
    ("MOAT_COST_ADVANTAGE", (8,10)), ("MOAT_SWITCHING_COSTS", (.92,.67)),
    ("MOAT_NETWORK_EFFECT", (.14,.06)), ("MOAT_INTANGIBLE_ASSETS", (.7, 9)),
    ("MOAT_EFFICIENT_SCALE", (.9,.65))])
def test_two_year_operating_evidence_and_excess_returns(method,values):
    rows = [MoatObservation(123,method,date(y,12,31),datetime(y+1,3,1,tzinfo=timezone.utc),
                            f"operating disclosure {y}", *values) for y in (2024,2025)]
    def passed(r=rows, y=YEARS, h=HURDLE):
        return qualified_moat(method,y,r,h,issuer_cik=123,as_of=NOW)
    assert passed()
    assert not passed([rows[0],replace(rows[1],second=0)])
    assert not passed([rows[0],replace(rows[1],known_at=NOW+timedelta(days=1))])
    assert not passed([rows[0],replace(rows[1],issuer_cik=456)])
    assert not passed(h=replace(HURDLE,wacc=.16))
    assert not passed(y=YEARS[:3])
    assert not passed(rows+[replace(rows[1], first=999)])
