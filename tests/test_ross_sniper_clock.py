from tools.ross.sniper_clock import refill, snapshot, simulate, score
import pytest


def book(at,size=100,b=108,stream=1):
    return (at,b,b+1,(stream,10),size,90)


def test_refill_needs_depletion_and_recovery_at_same_bid():
    initial=[book(15),book(15.1,50)]
    assert refill(initial+[book(15.2,95)])==1
    for last in (book(15.1),book(17),book(15.2,b=107),book(15.2,stream=2)):
        assert refill(initial+[last])==0


def sample():
    return ({0:((100,112,99,111),1000,10.1)},10,((110,111,105,106),200,15.1),
            [book(15),book(15.2,50),book(16,50),book(16.7),book(17.1),book(18,100,102)],
            [(15.7,106,15.6,1),(16.8,108,16.6,1)])


def test_clock_never_uses_final_bar_or_later_tick():
    chart,t,half,books,tape=sample()
    before=snapshot(chart,t,half,books,tape,7)
    assert before['exhaustion'] and before['refill'] and before['stop']==104
    chart[10]=((110,130,95,129),9999,20.1)
    tape.append((17,95,16.9,1))
    assert snapshot(chart,t,half,books,tape,7)==before
    assert simulate(chart,t,half,books,tape,7)['trial']['gross']==-7


@pytest.mark.parametrize('sec',[7,8,9])
def test_clock_rejects_missing_and_stale(sec):
    chart,t,half,books,tape=sample()
    assert snapshot(chart,t,half,books,[],sec) is None
    assert snapshot(chart,t,half,books[:1],tape,sec) is None
    assert snapshot(chart,t,(*half[:2],20.1),books,tape,sec) is None


def test_developing_close_not_red():
    chart,t,half,books,tape=sample()
    assert snapshot(chart,t,half,books,tape+[(16.9,111,16.8,1)],7) is None


def test_duplicate_opportunity_rejected():
    with pytest.raises(ValueError,match='duplicate'):
        score([dict(cid=4,t=10)]*2,'2026-12-24')


def test_selector_skips_single_outlier():
    from tools.ross.sniper_clock import choose_kit
    f=snapshot(*sample(),7)
    data=[dict(arms={"7":dict(features=f,trial={"gross":g})}) for g in [100,0,0]]
    assert choose_kit(data,3)=={"UNKNOWN":"SKIP"}
    positive=[dict(arms={"7":dict(features=f,trial={"gross":g})}) for g in [3,4,5]]
    assert choose_kit(positive,3)["UNKNOWN"]!="SKIP"
