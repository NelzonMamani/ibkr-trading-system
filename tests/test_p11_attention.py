from datetime import datetime,timedelta
from zoneinfo import ZoneInfo
from dataclasses import replace
import pytest
from src.strategies.event_earnings_reaction.attention import AttentionEvidence, OtherRelease, attention_signal

NY=ZoneInfo('America/New_York')
RELEASE=datetime(2026,10,30,16,2,tzinfo=NY)
END=datetime(2026,11,2,16,tzinfo=NY)
CROWD=tuple(OtherRelease(str(i),f'e{i}',RELEASE,RELEASE) for i in range(10))
ROW=AttentionEvidence(1,'ABC','subject',RELEASE,2,RELEASE.replace(hour=16,minute=0),
                      END,END,100,101,100,100,'sim:adjusted-closes',CROWD)


def signal(method,row):
    return attention_signal(method,row,con_id=1,event_id='subject',released_at=RELEASE,
                            as_of=END+timedelta(days=1))


@pytest.mark.parametrize('method',['CROWDED_RELEASE_UNDERREACTION','FRIDAY_RELEASE_UNDERREACTION'])
def test_requires_modest_observed_relative_response(method):
    assert signal(method,ROW)=='LONG'
    assert signal(method,replace(ROW,stock_end=99))=='BEARISH'
    assert signal(method,replace(ROW,benchmark_end=101)) is None
    assert signal(method,replace(ROW,stock_end=107)) is None
    assert signal(method,replace(ROW,known_at=END+timedelta(days=2))) is None


def test_crowding_excludes_duplicate_subject_and_late_report():
    name='CROWDED_RELEASE_UNDERREACTION'
    for last in (CROWD[0],replace(CROWD[-1],issuer_id='ABC'),
                 replace(CROWD[-1],known_at=END+timedelta(hours=1))):
        assert signal(name,replace(ROW,other_releases=CROWD[:-1]+(last,))) is None
