from tools.ross.exit_matrix import evaluate,compare


def grid(*moves, trigger=100):
    books=[(0,99,100,1)]+[(t,b,b+1,s) for t,b,s in moves]
    return evaluate(books,0,95,trigger)


def test_same_path_and_target_cap():
    result=grid((1,115,1),(2,90,1))
    assert set(result)=={'30','60','120'}
    for arm in result.values():
        assert len(arm)==18
        assert arm['FIXED_2R']==('OBSERVED',10)
        assert arm['FIXED_3R']==('OBSERVED',15)


def test_no_early_break_and_no_stream_bridge():
    r=grid((.2,98,1),(.4,98,1),(1,115,2),trigger=104)
    assert r['30']['FAILED_BREAK']==('NO_CONFIRMED_BREAK',None)
    assert r['30']['FIXED_2R']==('INTERRUPTED',None)


def test_different_horizons_and_censoring():
    r=grid(*[(i,101,1) for i in range(1,31)],(33,105,1))
    assert r['30']['FIXED_2R']==('OBSERVED',1)
    assert r['60']['FIXED_2R']==('INTERRUPTED',None)
    out=compare([dict(symbol='XYZ',execution_allowed=False,exit_matrix={'ROSS':r})])
    assert out['ROSS']['30']['FIXED_3R']['matched']==1
    assert out['ROSS']['60']['FIXED_3R']['matched']==0


def test_stop_overshoot_and_early_failure():
    r=grid((.2,98,1),(.4,98,1),(.5,89,1))['120']
    assert r['FAILED_BREAK']==('OBSERVED',-2)
    assert r['FIXED_2R']==('OBSERVED',-11)


def test_mismatched_observation_windows_never_count_as_horizon_gain():
    from tools.ross.exit_matrix import matched_horizons
    rows=[]
    for symbol,values in [('AAA',[1,2,3]),('BBB',[10,None,None]),('CCC',[-1,-1,-4])]:
        trial={str(t):{'FIXED_2R':('OBSERVED' if v is not None else 'INCOMPLETE',v)}
               for t,v in zip((30,60,120),values)}
        rows.append(dict(symbol=symbol,execution_allowed=False,exit_matrix={'ROSS':trial}))
    r=matched_horizons(rows)['ROSS']['FIXED_2R']
    assert r['paired']==2 and r['eligible']==3
    assert r['change_120_vs_30']==-1 and r['change_without_best_symbol']==-3
