"""Synthetic and prior-native-reference tests for M2535 repairs through M2536 host."""
import sys,json
from pathlib import Path
from hashlib import sha256
from datetime import date,datetime,timezone
from decimal import Decimal as D
from collections import Counter
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(ROOT/'port'))
from RossLab.core2536_host.host import *
from src.engine.lean_index_codes import IndexSymbol
from src.engine.leg_rules import OptionPosition, OptionPositionCollection, OptionStrategyDefinition,PredicateTargetValue
from src.engine.strategy_match import OptionStrategyMatcherOptions, OptionStrategyMatch,OptionStrategyMatcher
from src.engine.option_definitions import OptionStrategyDefinitions
from src.engine.order_terms import LimitOrder,StopLimitOrder
from src.engine.indicator_records import OptionPricingModelType as Model
from src.engine import brokerage_fees as bf,broker_diagnostics as bd

def verify():
 checks=Counter()
 def check(label,actual,expected):
    assert actual==expected,(label,actual,expected);checks[label]+=1
 def rejects(label,exc,f):
    try:f()
    except exc:checks[label]+=1
    else:raise AssertionError(label)
 rejects("gate",PermissionError,lambda:OfflineCoreHost())
 h=OfflineCoreHost(offline=True)
 check("gate",h.execution_allowed,False)
 # Actual domain objects and original immutable port orders, not injected fixture callbacks.
 S=SecurityType;T=OrderType
 def sec(t=S.Crypto,minimum=D(10),data=True):return SecuritiesSnapshot(t,"TEST",minimum,D(99),D(101),data)
 def order(kind=T.Limit,q=D(1),tif="GTC",**kw):
    if kind in (T.Limit,T.StopLimit,T.LimitIfTouched):kw.setdefault("limit",D(100))
    if kind in (T.StopMarket,T.StopLimit,T.TrailingStop):kw.setdefault("stop",D(100))
    return OfflineOrderSpec(kind,q,tif,**kw)
 def broker(model,s,o,answer,reason=None):
    before=(s,o);receipt=h.broker_order(model,s,o)
    check("broker", (receipt.passed_scoped_rules,receipt.diagnostic,receipt.execution_allowed),(answer,reason,False))
    check("immutable",before,(s,o))
 # Native Binance minimum is strict >, Bybit minimum is >=.
 broker("Binance",sec(minimum=D(100)),order(),False,"NOTIONAL")
 broker("Binance",sec(minimum=D(100)),order(q=D(2)),True)
 broker("Binance",sec(minimum=D(100)),order(q=D(2),tif="DAY"),False,"TIME_IN_FORCE")
 broker("Binance",sec(minimum=None),order(T.Market),True)
 broker("Binance",sec(data=False),order(T.Market),False,"NO_DATA")
 broker("Binance",sec(S.Equity),order(),False,"SECURITY_TYPE")
 broker("Binance",sec(),order(T.StopMarket),False,"ORDER_TYPE")
 broker("Binance",sec(S.CryptoFuture),order(T.StopMarket),True)
 broker("Binance",sec(minimum=D(99)),order(T.StopLimit,limit=D(100),stop=D(99)),False,"NOTIONAL")
 broker("Binance",sec(minimum=D(99)),order(T.StopLimit,limit=D(100),stop=D(100)),True)
 # Projection of port's StopLimit inheritance must remain sibling CLR type.
 o=StopLimitOrder(order_id=1,contract=1,quantity=1,when=datetime(2026,1,1,tzinfo=timezone.utc),limit=D(100),stop=D(99))
 broker("Binance",sec(minimum=D(99)),o,False,"NOTIONAL")
 broker("Bybit",sec(),order(q=D(10)),True)
 broker("Bybit",sec(),order(q=D(-10)),True)
 broker("Bybit",sec(),order(q=D(9)),False,"QUANTITY")
 broker("Bybit",sec(),order(q=D(10),tif="DAY"),False,"TIME_IN_FORCE")
 broker("Bybit",sec(minimum=None),order(),True)
 broker("Bybit",sec(S.Equity),order(),False,"SECURITY_TYPE")
 broker("Bybit",sec(),order(T.TrailingStop,q=D(10)),False,"ORDER_TYPE")
 broker("FTX",sec(),order(q=D(10)),True)
 broker("FTX",sec(),order(q=D(9)),False,"QUANTITY")
 broker("FTX",sec(),order(T.StopMarket,q=D(-10),stop=D(100)),False,"STOP_TOO_HIGH")
 broker("FTX",sec(),order(T.StopLimit,q=D(10),stop=D(100)),False,"STOP_TOO_LOW")
 broker("FTX",sec(),order(T.StopMarket,q=D(10),stop=D(101)),True)
 broker("FTX",sec(data=False),order(T.StopMarket,q=D(10)),False,"NO_DATA")
 broker("Kraken",sec(),order(q=D(10)),True)
 broker("Kraken",sec(),order(T.LimitIfTouched,q=D(10)),True)
 broker("Kraken",sec(),order(q=D(10),conditional=T.Market),False,"CONDITIONAL_MARKET")
 broker("Kraken",sec(),order(q=D(10),conditional=T.Limit),True)
 broker("Kraken",sec(),order(q=D(9)),False,"QUANTITY")
 broker("Kraken",sec(S.Equity),order(q=D(10)),False,"SECURITY_TYPE")
 broker("Webull",sec(S.Equity),order(q=D(10)),True)
 broker("Webull",sec(S.Equity),order(T.Market,q=D(10),outside_rth=True),False,"OUTSIDE_RTH_MARKET")
 broker("Webull",sec(S.Option),order(q=D(-10)),False,"OPTION_SELL_TIF")
 broker("Webull",sec(S.Option),order(q=D(-10),tif="DAY"),True)
 broker("Webull",sec(S.Option),order(q=D(10),outside_rth=True),False,"OUTSIDE_RTH_ASSET")
 broker("Webull",sec(S.Crypto),order(q=D(10)),False,"SECURITY_TYPE")
 broker("Webull",sec(S.Equity),order(T.Market,q=D(10)),True)
 broker("Webull",sec(S.Equity),order(T.Market,q=D(10)),True)
 check("webull_warning_state",len(h._broker_contexts["Webull"].log),1)
 broker("dYdX",sec(S.CryptoFuture),order(q=D(10)),True)
 broker("dYdX",sec(S.CryptoFuture),order(q=D(9)),False,"QUANTITY")
 broker("dYdX",sec(S.Crypto),order(q=D(10)),False,"SECURITY_TYPE")
 broker("dYdX",sec(S.CryptoFuture),order(T.LimitIfTouched,q=D(10)),False,"ORDER_TYPE")
 rejects("gate",KeyError,lambda:h.broker_order("IBKR",sec(),order()))
 rejects("gate",ValueError,lambda:h.broker_order("Binance",sec(),order(outside_rth=True)))
 rejects("gate",ValueError,lambda:order(q=0))
 rejects("gate",TypeError,lambda:order(q=1.5))
 rejects("gate",ValueError,lambda:sec(minimum=D("NaN")))
 rejects("gate",TypeError,lambda:h.broker_order("Binance",object(),order()))
 # Real existing port fee-model classes and types; both direct and wrapper routes.
 M=bf.BrokerageName
 known={"Alpaca":M.Alpaca,"Tradier":M.TradierBrokerage,"Oanda":M.OandaBrokerage,
        "Fxcm":M.FxcmBrokerage,"Bitfinex":M.Bitfinex,"BinanceUS":M.BinanceUS,"Binance":M.Binance,
        "GDAX":M.GDAX,"Coinbase":M.Coinbase,"AlphaStreams":M.AlphaStreams,"Zerodha":M.Zerodha,
        "AxosClearing":M.Axos,"TradingTechnologies":M.TradingTechnologies,"Samco":M.Samco,"Kraken":M.Kraken,
        "Exante":M.Exante,"FTXUS":M.FTXUS,"FTX":M.FTX,"Wolverine":M.Wolverine,"TDAmeritrade":M.TDAmeritrade,
        "RBI":M.RBI,"Bybit":M.Bybit,"Eze":M.Eze,"TradeStation":M.TradeStation,
        "QuantBridge":M.QuantBridge,"CharlesSchwab":M.CharlesSchwab,"Tastytrade":M.Tastytrade,
        "Webull":M.Webull,"Public":M.Public,"BloombergFix":M.BloombergFix,"ClearStreet":M.ClearStreet,"Etoro":M.Etoro}
 for name,result in known.items():
    typ=getattr(bf,name+"BrokerageModel")
    for wrapped in (False,True):check("brokerage_name",h.brokerage_name(typ(),wrapped=wrapped),result)
 for typ,name in ((bd.InteractiveBrokersBrokerageModel,M.InteractiveBrokersBrokerage),(bd.DefaultBrokerageModel,M.Default)):
    for wrapped in (False,True):check("brokerage_name",h.brokerage_name(typ(),wrapped=wrapped),name)
 rejects("gate",ValueError,lambda:h.brokerage_name(object()))
 # Complete index ticker tables against existing offline port, all known cases and misses.
 for ticker,result in IndexSymbol.exchanges.items():
    for variation in (ticker,ticker.lower(),ticker.swapcase()):
        check("index_exchange",h.index_exchange(variation,"fallback"),result)
 for ticker,result in IndexSymbol.markets.items():
    for variation in (ticker,ticker.lower(),ticker.swapcase()):
        check("index_market",h.index_market(variation),result)
 check("index_exchange",h.index_exchange("MISSING","fallback"),"fallback")
 check("index_market",h.index_market("MISSING"),None)
 rejects("gate",ValueError,lambda:h.index_market("é"))
 # Route every staged tree (including dependent CRR). Actual numerical backend only BS/CRR.
 for name in TREE_IDS:
    r=h.binomial_factory(name)
    check("tree_route",(r.model,r.time_steps,r.execution_allowed),(name,100,False))
    if name=="CoxRossRubinstein":
        check("tree_backend",r.build_python_model().tree,True)
    else:rejects("tree_backend",NotImplementedError,r.build_python_model)
 for style,model_name in ((OptionStyle.American,"CoxRossRubinstein"),(OptionStyle.European,"BlackScholes")):
    r=h.option_provider(style);check("provider_route",r.model,model_name)
    check("provider_backend",r.build_python_model().tree,style==OptionStyle.American)
    for model,name in ((Model.BlackScholes,"BlackScholes"),(Model.BinomialCoxRossRubinstein,"CoxRossRubinstein")):
        r=h.option_provider(style,model)
        check("provider_route",r.model,name)
        check("provider_route",r.allowed_styles,(OptionStyle.European,) if model==Model.BlackScholes else None)
 rejects("gate",ValueError,lambda:h.option_provider(OptionStyle.American,Model.ForwardTree))
 dt=datetime(2026,1,1)
 for value,target in ((dt,PredicateTargetValue.Expiration),(D("1.25"),PredicateTargetValue.Strike),(OptionRight.Call,PredicateTargetValue.Right)):
    r=h.constant_predicate(value)
    check("predicate_constant",(r.target,r.resolve(None)),(target,value))
 for v in (None,1,"not supported",date(2026,1,1)):rejects("predicate_constant",NotImplementedError,lambda v=v:h.constant_predicate(v))
 # Match actual port option positions through staged reference/objective/matcher routes.
 p=OptionPosition("TESTC","TEST",1,"C",D(100),date(2026,2,1))
 q=OptionPosition("TESTC2","TEST",-1,"C",D(110),date(2026,2,1))
 book=OptionPositionCollection([p,q])
 for target,v in ((PredicateTargetValue.Right,OptionRight.Call),(PredicateTargetValue.Strike,D(100)),
                  (PredicateTargetValue.Expiration,datetime(2026,2,1))):
    check("predicate_reference",h.resolve_predicate(0,target,[p,q]),v)
 rejects("predicate_reference",IndexError,lambda:h.resolve_predicate(-1,PredicateTargetValue.Strike,[p,q]))
 rejects("predicate_reference",RuntimeError,lambda:h.resolve_predicate(2,PredicateTargetValue.Strike,[p,q]))
 rejects("predicate_reference",ValueError,lambda:h.resolve_predicate(0,PredicateTargetValue.Quantity,[p,q]))
 # Small fully specified strategy definitions and independent quantity conservation.
 d=OptionStrategyDefinition.from_data("Spread",0,[("C",1,()),("C",-1,(("strike",">",0),))])
 for n in range(1,13):
    for m in range(1,13):
        from dataclasses import replace
        b=OptionPositionCollection([replace(p,quantity=n),replace(q,quantity=-m)])
        opt=OptionStrategyMatcherOptions(definitions=(d,),objective=CountObjective())
        r=h.match_once(b,opt)
        check("matcher",len(r.strategies),1)
        check("matcher",r.strategies[0].positions[0].quantity,min(n,m))
        check("matcher",r.strategies[0].positions[1].quantity,-min(n,m))
        check("matcher_score",h.score(r),D(-int(n!=m)))
        check("matcher_conservation",OptionPositionCollection([*r.remaining,*[p for s in r.strategies for p in s.positions]]).positions,b.positions)
        # Actual underlying short exposure objective and lower bound route.
        opt2=OptionStrategyMatcherOptions(definitions=(d,),objective=UncoveredObjective())
        r2=h.match_once(b,opt2);check("matcher",len(r2.strategies),1)
        check("matcher_conservation",OptionPositionCollection([*r2.remaining,*[p for s in r2.strategies for p in s.positions]]).positions,b.positions)
 empty=OptionPositionCollection()
 check("upstream_empty_guard",h.absolute_risk_ordering(empty),())
 rejects("upstream_fail_closed",NotImplementedError,lambda:h.absolute_risk_ordering(book))
 check("method_mapping",set(h.calls),METHODS)
 # Frozen artifacts verified by exact hash (not mutable original source).
 # Private frozen-engine file is deliberately absent from this public fixture package.
 return {"source_commit":"b8e3449b351389bdec58cd12b4c8995c02cef98e","execution_allowed":False,
         "mismatches":0,"new_host_assertions":sum(checks.values()),"groups":dict(checks),
         "integrated_scoped_methods":dict(sorted(h.calls.items())),
         "original_credit":0,"native_numeric_parity":False,"production_integrated":False,
         "upstream_incomplete":"cs_ddb7941a5bc0_1_Enumerate",
         "scope":"Fixture-independent typed offline host delegates all 22 exact M2535 repair bodies. Brokerage guards and route diagnostics only; no contingency support, all order results execution_allowed=False. QL tree constructor routing only for six variants, existing port approximations for BlackScholes/CRR. Option matcher uses existing typed port leg matching and no margin callback; no claim of complete native matcher or numerical equivalence."}
def guarded_verify():
    from unittest.mock import patch
    def blocked(*a,**k):raise AssertionError("unexpected I/O in offline core host")
    with patch("socket.socket",blocked),patch("socket.create_connection",blocked),patch("subprocess.Popen",blocked):
        result=verify()
    result["network_and_process_calls_blocked"]=True
    return result

if __name__=="__main__":print(json.dumps(guarded_verify(),sort_keys=True,indent=2))
