from dataclasses import replace
from test_p20_conditional_sleeves import study
from test_p20_market_regimes import market_fixture
from test_p20_meta_runner import configured_runner, request, returns, run


def test_regime_specific_evidence_excludes_underperformer_through_runner(monkeypatch):
    market, now = market_fixture('SMA_TREND')
    row = request(now, 'SMA_TREND', market)
    names = ('P01', 'P02', 'P03')
    row = replace(row, permissions=row.permissions+(replace(row.permissions[0],sleeve='P03'),),
                  returns=returns(names,now))
    original = study()
    def with_second_sleeve(w):
        return replace(w,outcomes=w.outcomes+(('P02',w.outcomes[0][1],.001),))
    evidence = replace(original,model_id='SMA_TREND',universe=names,trials=3,
                       pairs=tuple((with_second_sleeve(a),with_second_sleeve(b)) for a,b in original.pairs))
    row = replace(row,conditional_study=evidence)
    result = run(configured_runner(monkeypatch,now),row,now)
    assert set(dict(result.weights)) == {'P01','P02'}
    assert result.cash_weight > 0
    wrong = replace(row,conditional_study=replace(evidence,model_id='ANOTHER_RULE'))
    assert run(configured_runner(monkeypatch,now),wrong,now) is None
