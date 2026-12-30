from types import SimpleNamespace as NS
import pytest
from src.core.ross_research_routes import ranked_focus, source
from tools.ross.route_report import tables, export


def sample():
    journal = NS(failed=False,closed=False)
    release = NS(scope=(1,),journal=journal,attempted=False,rejection=None,focus_streams=NS(disabled=False))
    rows = [NS(symbol=s,con_id=i) for i,s in enumerate("ABCDEF",1)]
    return [release,journal,list("ABCDEF"),rows,[rows[0]],["A"]]


def test_dual_and_fallback():
    args=sample()
    rows, info=ranked_focus("COMPARE",*args,fresh=True)
    assert [r.symbol for r in rows]==list("BCDE")
    assert rows[0] is args[3][1]
    assert source(dict(top5=info,automatic=["A"]),"A")=="ROSS+TOP5"
    assert source(dict(top5=info),"C")=="TOP5"
    assert source(dict(manual=["F"]),"F")=="MANUAL"
    assert not ranked_focus("FALLBACK",*args,fresh=True)[0]
    args[-2:]=[[],[]]
    assert ranked_focus("FALLBACK",*args,fresh=True)[0]==args[3][:5]
    assert not ranked_focus("OFF",*args,fresh=True)[0]
    assert not ranked_focus("COMPARE",*args,fresh=False)[0]


def test_same_contract_and_unsafe_candidates():
    args=sample()
    args[3][1].halted=True
    args[3][2].execution_eligible=False
    args[3][3].con_id=args[3][4].con_id
    rows,info=ranked_focus("COMPARE",*args,fresh=True)
    assert not rows
    assert set(info["excluded"])==set("BCDE")
    assert "F" not in info["ranks"]


@pytest.mark.parametrize("flag",["attempted","rejection","closed","disabled","failed"])
def test_no_rearm(flag):
    args=sample()
    target = args[1] if flag in ("closed","failed") else args[0].focus_streams if flag=="disabled" else args[0]
    setattr(target,flag,True)
    assert ranked_focus("COMPARE",*args,fresh=True)[0]==[]


def fixture():
    sel=dict(cycle="c",top5={"accepted":["B"],"ranks":{"B":1}},automatic=["A"],manual=["C"],
             evaluated=["A","B","C"],setups=["B"])
    d=dict(selection=sel,signal=dict(cycle="c",symbol="B",setup_family_id="ABCD",occurrence_id="o"),
           entry_utc="time",con_id=2,signal_utc="seen",state="MATCHED",
           first_touch={"parallel":{"30":{"FIXED_2R":dict(state="OBSERVED",gross_cents=2),
                                          "ADAPTIVE_TRAIL":dict(state="OBSERVED",gross_cents=-1)}}})
    d["first_touch"]["parallel"]["30"].update({str(i):dict(state="OBSERVED",gross_cents=0) for i in range(16)})
    return dict(run="r",execution_allowed=False,lane="PAPER_SIGNAL_SHADOW",route_cycles=[sel],
                decisions=[d,d],receipt_review=dict(state="NO_ENTRY"))


def test_mark_duplicates_and_keep_receipts_separate(tmp_path):
    r=fixture()
    t=tables([r])
    assert len(t["focus"])==3
    assert len(t["shadow_scores"])==18 and all(x["n"]==1 for x in t["shadow_scores"])
    assert t["shadow_scores"][0]["route"]=="TOP5"
    assert t["paper_receipts"][0]["net_r"] is None
    assert all(s["review_label"]=="UNREVIEWED" for s in t["signals"])
    with pytest.raises(ValueError):
        tables([r,r])
    export([r],tmp_path/"review")
    with pytest.raises(FileExistsError):
        export([r],tmp_path/"review")
    r["decisions"][0]["first_touch"]["parallel"]["30"]["FIXED_2R"]["state"]="GAPPED"
    assert not tables([r])["shadow_scores"]


def test_no_trigger_required_for_pattern_review():
    from src.core.ross_research_routes import pattern_evidence
    traces=[NS(symbol="B", cycle_id="t",detected_pattern_ids=["ABCD","ABCD","FLAG"]),
            NS(symbol="B", cycle_id="old",detected_pattern_ids=["STALE"]),
            NS(symbol="Z", cycle_id="t",detected_pattern_ids=["WRONG"])]
    r=fixture()
    r["route_cycles"][0]["patterns"]=pattern_evidence(traces,"t",{"B"})
    r["decisions"]=[]
    result=tables([r])
    assert [p["pattern"] for p in result["pattern_reviews"]]==["ABCD","FLAG"]
    assert not result["shadow_scores"]


def test_journal_to_parallel_results(tmp_path):
    from test_ross_paper_experiments import journal, stamp
    from tools.ross.paper_experiments import review
    def assign(rows):
        rows[1]["data"].update(automatic=["AAA"], top5={"accepted":["BBB"],"ranks":{"BBB":1}},
             contracts={"AAA":41,"BBB":42}, streams={s:dict(con_id=i+40,epoch=1,request=i)
                                                    for i,s in enumerate(["AAA","BBB"],1)})
        for row in rows:
            if row["event"]=="SIGNAL":
                row["data"].update(trigger_level=9.99, timeframe="10s")
            if row["event"]=="QUOTE_FIELD":
                row["data"].update(continuous=True,requested_at=stamp(0))
    report=review(journal(tmp_path,("AAA","BBB"),assign))
    result=tables([report])
    assert {r["route"] for r in result["signals"]}=={"AUTOMATIC","TOP5"}
    assert len(result["shadow_trials"])==2*18*3
    assert result["paper_receipts"][0]["state"]=="MISSING_RESOLUTION"
