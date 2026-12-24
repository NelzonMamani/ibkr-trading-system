from tools.ross.sniper_forecast import features, barrier, evaluate


def q(t,b,s=1):
    return (t,b,b+1,s,200,100)


def test_prediction_prefix_ignores_future_and_other_streams():
    chart={0:((100,110,99,109),500,10.1),10:((110,111,104,108),250,20.1)}
    quotes=[q(18,102,2),q(19,106),q(20.3,107)]
    f=features(chart,10,quotes,2,103,112)
    assert f["bid_change"]==.2
    chart[20]=((110,135,100,133),800,30.2)
    assert f==features(chart,10,quotes+[q(21,140)],2,103,112)


def test_first_touch_stop_and_unknown():
    books=[q(20,107),q(21,103),q(22,112)]
    assert barrier(books,0,103,112,30) is False
    assert barrier([q(20,107),q(21,112),q(22,103)],0,103,112,30)
    assert barrier([q(20,107),q(23,112)],0,103,112,30) is None
    assert barrier([q(20,107),q(21,112,2)],0,103,112,30) is None
    assert barrier([q(20,107)],0,103,112,30) is None


def test_third_bar_deadline_excludes_next_bar():
    assert barrier([q(29,107),q(30,112)],0,103,112,30) is False


def test_no_duplicate_clock():
    import pytest
    x=dict(edge=100, cid=11, prefix={})
    with pytest.raises(ValueError,match='duplicate'):
        evaluate([x,x],"2026-12-24")
