"""Explicit offline P0 adapter for M2535's verified repair bodies.

Apache-2.0 source lineage: port/third_party/lean/LICENSE.
No broker handles, I/O, orders, production monkeypatches, or implicit fallback.
Existing port domain types are used where possible. Six non-CRR tree models
expose construction routes only: numerical evaluation remains unavailable.
This is scoped integration, not a claim of complete native runtime equivalence.
"""
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal as D
from enum import Enum
from pathlib import Path
from types import SimpleNamespace as NS, MappingProxyType
import sys,json,inspect
from hashlib import sha256

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(ROOT/'port'))

from RossLab import staged_dispatch2535 as dispatch
from third_party.lean.structured import runtime as rt, common_0, common_1, common_5, common_7, common_8, common_9, common_e
from src.engine.lean_markets import Market, SecurityType, OptionRight, OptionStyle
from src.engine.order_replay import OrderType, OrderDirection
from src.engine.order_terms import Order, DayTimeInForce, GoodTilCanceledTimeInForce
from src.engine import brokerage_fees as bf, broker_diagnostics as bd
from src.engine.leg_rules import (OptionPosition, OptionPositionCollection, PredicateTargetValue,
                                  ConstantOptionStrategyLegPredicateReferenceValue, OptionStrategyDefinition)
from src.engine.strategy_match import (OptionStrategyMatcher, OptionStrategyMatcherOptions, OptionStrategyMatch,
    UnmatchedPositionCountOptionStrategyMatchObjectiveFunction as CountObjective,
    UncoveredShortQuantityOptionStrategyMatchObjectiveFunction as UncoveredObjective)
from src.engine.indicator_records import OptionPricingModelType
from src.engine.lean_option_prices import QLOptionPriceModel as PythonPricingModel


BROKER_IDS={
 "Binance":"cs_08c6c0738c6b_12_CanSubmitOrder",
 "Bybit":"cs_8f5b7749ae05_8_CanSubmitOrder",
 "FTX":"cs_136ca45aeb03_8_CanSubmitOrder",
 "Kraken":"cs_708b01027479_7_CanSubmitOrder",
 "Webull":"cs_5d497de0542c_3_CanSubmitOrder",
 "dYdX":"cs_bb274d030b24_7_CanSubmitOrder",
}
TREE_IDS={
 "JarrowRudd":"cs_8e07a6e31b6a_7_BinomialJarrowRudd",
 "CoxRossRubinstein":"cs_8e07a6e31b6a_8_BinomialCoxRossRubinstein",
 "AdditiveEQPBinomialTree":"cs_8e07a6e31b6a_9_AdditiveEquiprobabilities",
 "Trigeorgis":"cs_8e07a6e31b6a_10_BinomialTrigeorgis",
 "Tian":"cs_8e07a6e31b6a_11_BinomialTian",
 "LeisenReimer":"cs_8e07a6e31b6a_12_BinomialLeisenReimer",
 "Joshi4":"cs_8e07a6e31b6a_13_BinomialJoshi",
}
BROKER_NAME="cs_113ff9b0e2cb_1_GetBrokerageName"
IDX_EXCHANGE="cs_e4cfc930bcef_0__indexExchange"
IDX_MARKET="cs_e4cfc930bcef_1__indexMarket"
PROVIDER="cs_4468fafdef65_3_GetOptionPriceModel"
STATIC_PROVIDER="cs_4468fafdef65_4_GetOptionPriceModel"
CONSTANT="cs_7377106a5603_2_Create"
RESOLVE="cs_6e6473d3e342_1_Resolve"
SCORE="cs_2eb8e0ec87d0_0_ComputeScore"
MATCH="cs_9947dddc6391_2_MatchOnce"
METHODS=frozenset([*BROKER_IDS.values(), *TREE_IDS.values(), BROKER_NAME, IDX_EXCHANGE, IDX_MARKET,
                   PROVIDER, STATIC_PROVIDER, CONSTANT, RESOLVE, SCORE, MATCH])


def strict_decimal(value):
    if isinstance(value,bool) or isinstance(value,float):
        raise TypeError("exact Decimal, integer or decimal text required")
    value=D(value)
    if not value.is_finite():
        raise ValueError("finite Decimal required")
    return value


class _NullableMin(D):
    HasValue=True


class _NullMin:
    HasValue=False


class _Order:
    @property
    def AbsoluteQuantity(self):
        return abs(self.Quantity)
    def GetContingencyLink(self,role):return None
    def GetSiblingLink(self):return None


# Different CLR sibling classes, not the whole-share port's inheritance hierarchy.
class _MarketOrder(_Order):pass
class _LimitOrder(_Order):pass
class _StopMarketOrder(_Order):pass
class _StopLimitOrder(_Order):pass


class _KrakenProperties:
    def __init__(self, conditional):
        self.ConditionalOrder=conditional


class _WebullProperties:
    def __init__(self, outside):
        self.OutsideRegularTradingHours=outside


ORDER_CLASSES={OrderType.Market:_MarketOrder,OrderType.Limit:_LimitOrder,
              OrderType.StopMarket:_StopMarketOrder,OrderType.StopLimit:_StopLimitOrder}


@dataclass(frozen=True)
class SecuritiesSnapshot:
    asset: SecurityType
    symbol: str
    minimum_order_size: D|None
    bid: D
    ask: D
    has_data: bool=True
    def __post_init__(self):
        if type(self.asset) is not SecurityType or not self.symbol or type(self.symbol) is not str:
            raise ValueError("security type and symbol required")
        if type(self.has_data) is not bool:
            raise ValueError("has_data must be bool")
        bid,ask=strict_decimal(self.bid),strict_decimal(self.ask)
        if bid<0 or ask<bid or (self.has_data and bid<=0):
            raise ValueError("invalid quote")
        minimum=None if self.minimum_order_size is None else strict_decimal(self.minimum_order_size)
        if minimum is not None and minimum<0:
            raise ValueError("negative minimum order size")
        object.__setattr__(self,"bid",bid); object.__setattr__(self,"ask",ask)
        object.__setattr__(self,"minimum_order_size",minimum)


@dataclass(frozen=True)
class OfflineOrderSpec:
    kind: OrderType
    quantity: D
    tif: str="GTC"
    limit: D|None=None
    stop: D|None=None
    outside_rth: bool=False
    conditional: OrderType|None=None
    def __post_init__(self):
        if type(self.kind) is not OrderType or self.tif not in {"GTC","DAY"}:
            raise ValueError("explicit known order kind and TIF required")
        qty=strict_decimal(self.quantity)
        if not qty:raise ValueError("nonzero quantity required")
        object.__setattr__(self,"quantity",qty)
        if type(self.outside_rth) is not bool or self.conditional is not None and type(self.conditional) is not OrderType:
            raise ValueError("invalid order properties")
        required={OrderType.Limit:("limit",),OrderType.StopMarket:("stop",),
                  OrderType.StopLimit:("limit","stop"),OrderType.TrailingStop:("stop",),
                  OrderType.LimitIfTouched:("limit",)}.get(self.kind,())
        for field in ("limit","stop"):
            x=getattr(self,field)
            if field in required:
                if x is None or strict_decimal(x)<=0:raise ValueError("positive order price required")
                object.__setattr__(self,field,strict_decimal(x))
            elif x is not None:raise ValueError("unexpected order price")
    @classmethod
    def from_port_order(cls,o):
        if not isinstance(o,Order):raise TypeError("port order required")
        if type(o.tif) is GoodTilCanceledTimeInForce:tif="GTC"
        elif type(o.tif) is DayTimeInForce:tif="DAY"
        else:raise ValueError("TIF outside host scope")
        return cls(o.kind,D(o.quantity),tif,getattr(o,"limit",None),getattr(o,"stop",None))


@dataclass(frozen=True)
class ValidationReceipt:
    model: str
    passed_scoped_rules: bool
    diagnostic: str|None
    execution_allowed: bool=False


@dataclass(frozen=True)
class _Message:
    Type: str
    Code: str
    Message: str


def _message_type(*args):return _Message(*args)


def _broker_context(model):
    # Unknown or unrepresented fields never quietly authorize an order.
    # Source-native control flow calls existing generated base, size and contingent
    # guards. Message tokens are scoped diagnostics, not native literal text parity.
    default=NS(NoDataForSymbol="NO_DATA",UnsupportedSecurityType=lambda *a:"SECURITY_TYPE",
      UnsupportedOrderType=lambda *a:"ORDER_TYPE",InvalidOrderQuantity=lambda *a:"QUANTITY",
      InvalidOrderSize=lambda *a:"NOTIONAL",UnsupportedTimeInForce=lambda *a:"TIME_IN_FORCE",
      UnsupportedContingentOrders=lambda *a:"CONTINGENT_NOT_SUPPORTED",
      UnsupportedMarketOnOpenOrdersForFuturesAndFutureOptions="MOO_UNSUPPORTED")
    c=NS(SecurityType=SecurityType,OrderType=OrderType,OrderDirection=OrderDirection,
        Math=NS(Abs=abs),BrokerageMessageType=NS(Warning="Warning"),BrokerageMessageEvent=_message_type,
        MarketOrder=_MarketOrder,LimitOrder=_LimitOrder,StopMarketOrder=_StopMarketOrder,
        StopLimitOrder=_StopLimitOrder,KrakenOrderProperties=_KrakenProperties,WebullOrderProperties=_WebullProperties,
        DayTimeInForce=DayTimeInForce,GoodTilCanceledTimeInForce=GoodTilCanceledTimeInForce,
        BaseApiEndpoint="OFFLINE",_marketOrderDayTimeInForceLogged=False,
        Messages=NS(DefaultBrokerageModel=default,
          BinanceBrokerageModel=NS(UnsupportedOrderTypeWithLinkToSupportedTypes=lambda *a:"ORDER_TYPE"),
          FTXBrokerageModel=NS(TriggerPriceTooHigh="STOP_TOO_HIGH",TriggerPriceTooLow="STOP_TOO_LOW"),
          KrakenBrokerageModel=NS(UnsupportedConditionalMarketOrder="CONDITIONAL_MARKET"),
          WebullBrokerageModel=NS(InvalidTimeInForceForOptionSellOrder=lambda *a:"OPTION_SELL_TIF",
            OutsideRegularTradingHoursNotSupportedForSecurityType=lambda *a:"OUTSIDE_RTH_ASSET",
            MarketOrdersNotSupportedOutsideRegularTradingHours=lambda:"OUTSIDE_RTH_MARKET")))
    c.Base=NS(CanSubmitOrder=lambda sec,ord:common_e.cs_ee9cca6388c2_4_CanSubmitOrder(c,sec,ord))
    c.IsValidOrderSize=lambda sec,qty:common_e.cs_ee9cca6388c2_19_IsValidOrderSize(c,sec,qty)
    c.ValidateContingentOrdersNotSupported=lambda order:common_5.cs_5c231ba8920c_1_ValidateContingentOrdersNotSupported(c,c,order)
    c.IsOrderSizeLargeEnough=lambda sec,qty:common_8.cs_8f5b7749ae05_9_IsOrderSizeLargeEnough(c,sec,qty)
    c.ValidateContingentOrder=lambda order,*args:(order.Contingency is None,None)
    c._supportedContingencyTypes=rt.HashSet()
    c.CanSubmitContingentOrder=lambda sec,ord:common_0.cs_08c6c0738c6b_11_CanSubmitContingentOrder(c,sec,ord)
    c._supportedOrderTypes=(common_7.cs_708b01027479_3__supportedOrderTypes(c) if model=="Kraken"
                           else common_1.cs_136ca45aeb03_0__supportedOrderTypes(c))
    c._supportedOrderTypesBySecurityType=common_5.cs_5d497de0542c_0__supportedOrderTypesBySecurityType(c)
    c.log=[]
    c.Log=NS(Trace=c.log.append)
    return c


def _views(model,sec,order):
    minimum=sec.minimum_order_size
    if model in ("Binance","Bybit"):
        minimum=_NullMin() if minimum is None else _NullableMin(minimum)
    security=NS(Type=sec.asset,Symbol=NS(SecurityType=sec.asset,Value=sec.symbol),
      SymbolProperties=NS(MinimumOrderSize=minimum),HasData=sec.has_data,
      AskPrice=sec.ask,BidPrice=sec.bid)
    cls=ORDER_CLASSES.get(order.kind,_Order)
    o=cls();o.Type=order.kind;o.Quantity=order.quantity
    o.Direction=OrderDirection.Buy if order.quantity>0 else OrderDirection.Sell
    o.TimeInForce=GoodTilCanceledTimeInForce() if order.tif=="GTC" else DayTimeInForce()
    o.LimitPrice=order.limit;o.StopPrice=order.stop;o.Contingency=None
    o.Properties=None
    if model=="Kraken" and order.conditional is not None:
        o.Properties=_KrakenProperties(ORDER_CLASSES.get(order.conditional,_Order)())
    elif model=="Webull" and order.outside_rth:
        o.Properties=_WebullProperties(True)
    return security,o


@dataclass(frozen=True)
class PricingRoute:
    model: str
    time_steps: int
    allowed_styles: tuple[OptionStyle,...]|None
    evaluation_available: bool
    execution_allowed: bool=False
    def build_python_model(self):
        if not self.evaluation_available:raise NotImplementedError("numerical backend not migrated for "+self.model)
        # Existing port approximations, not a claim of QLNet numerical equivalence.
        return PythonPricingModel(tree=self.model=="CoxRossRubinstein")


@dataclass(frozen=True)
class _EngineRoute:
    name: str
    steps: int
    process: object


class _RouteFactory:
    def __init__(self,build,allowedOptionStyles=None):
        self.build=build; self.styles=allowedOptionStyles
    def route(self):
        descriptor=object()
        engine=self.build(descriptor)
        if engine.process is not descriptor:raise RuntimeError("factory lost process")
        return PricingRoute(engine.name,engine.steps,None if self.styles is None else tuple(self.styles),
                            engine.name in {"BlackScholes","CoxRossRubinstein"})


@dataclass(frozen=True)
class PredicateConstant:
    value: object
    target: PredicateTargetValue
    def resolve(self,legs):return ConstantOptionStrategyLegPredicateReferenceValue(self.value).resolve(legs)


def _position_view(p):
    return NS(Right={"C":OptionRight.Call,"P":OptionRight.Put,None:None}[p.right],
              Strike=p.strike,Expiration=datetime.combine(p.expiration,datetime.min.time()) if p.expiration else None,
              Quantity=D(p.quantity),IsUnderlying=p.right is None)


def _reference_context():
    return NS(PredicateTargetValue=PredicateTargetValue,OptionRight=OptionRight,
              ConstantOptionStrategyLegPredicateReferenceValue=PredicateConstant,
              NotSupportedException=NotImplementedError,ArgumentOutOfRangeException=ValueError)


def _score_views(match):
    rows=[]
    for strategy in match.strategies:
        rows.append(NS(OptionLegs=rt.Seq(_position_view(p) for p in strategy.positions if p.right is not None),
                       UnderlyingLegs=rt.Seq(_position_view(p) for p in strategy.positions if p.right is None)))
    return NS(Strategies=rt.Seq(rows)),rt.Seq(_position_view(p) for p in match.remaining)


class _CountObjective:
    def __init__(self,host):self.host=host
    def GetType(self):return type(self)
    def ComputeScore(self,positions,match,unmatched):return self.host.score(match)


class _UncoveredObjective:
    def __init__(self,objective):self.objective=objective
    def GetType(self):return type(self)
    def ComputeScore(self,positions,match,unmatched):return self.objective.score(match)


class _BookViews(rt.Seq):
    def __init__(self,book):
        super().__init__(_position_view(p) for p in book)
        self.UnderlyingQuantity=0 if book.underlying is None else book.underlying.quantity


class OfflineCoreHost:
    def __init__(self,*,offline=False):
        if offline is not True:raise PermissionError("offline only; no trading authorization")
        manifest=json.loads((ROOT/'RossLab/core2535_sources/status.json').read_text())
        if set(manifest["staged_verified"])!=METHODS or manifest["execution_allowed"] is not False:
            raise RuntimeError("P0 repair identity set changed")
        self._methods=MappingProxyType({name:dispatch.resolve(name,offline=True) for name in sorted(METHODS)})
        self._broker_contexts={}
        self._calls={}
    @property
    def execution_allowed(self):return False
    @property
    def calls(self):return MappingProxyType(dict(self._calls))
    def _invoke(self,name,*args):
        self._calls[name]=self._calls.get(name,0)+1
        return self._methods[name](*args)

    def broker_order(self,model,sec,order):
        if type(sec) is not SecuritiesSnapshot:raise TypeError("immutable SecuritiesSnapshot required")
        if isinstance(order,Order):order=OfflineOrderSpec.from_port_order(order)
        if type(order) is not OfflineOrderSpec:raise TypeError("immutable OfflineOrderSpec required")
        if model not in BROKER_IDS:raise KeyError("unsupported offline brokerage scope")
        if (order.outside_rth and model!="Webull") or (order.conditional is not None and model!="Kraken"):
            raise ValueError("order properties outside model scope")
        c=self._broker_contexts.get(model)
        if c is None:
            c=self._broker_contexts[model]=_broker_context(model)
        s,o=_views(model,sec,order)
        passed,message=self._invoke(BROKER_IDS[model],c,s,o)
        return ValidationReceipt(model,bool(passed),None if message is None else message.Message)

    def brokerage_name(self,model,*,wrapped=False):
        # Existing typed fee models and diagnostics models, not broker instances.
        names={name:obj for name,obj in vars(bf).items() if name.endswith("BrokerageModel") and isinstance(obj,type)}
        names.update(DefaultBrokerageModel=bd.DefaultBrokerageModel,InteractiveBrokersBrokerageModel=bd.InteractiveBrokersBrokerageModel)
        # The generated method recognizes all known typed subclasses and wrapper.
        known=set(names.values())-{bf.IBrokerageModel}
        if type(model) not in known:raise ValueError("model outside offline host type registry")
        class Wrapper:
            def __init__(self,m):self.m=m
            def GetModel(self):return self.m
        c=NS(**names,BrokerageName=bf.BrokerageName,BrokerageModelPythonWrapper=Wrapper,
             ArgumentOutOfRangeException=lambda *a:ValueError("unmapped brokerage"))
        return self._invoke(BROKER_NAME,c,Wrapper(model) if wrapped else model)

    def index_exchange(self,ticker,fallback):
        c=NS(Market=Market);table=self._invoke(IDX_EXCHANGE,c)
        found,value=table.TryGetValue(ticker)
        return value if found else fallback

    def index_market(self,ticker):
        c=NS(Market=Market);table=self._invoke(IDX_MARKET,c)
        found,value=table.TryGetValue(ticker)
        return value if found else None

    def _pricing_context(self):
        c=NS(OptionPricingModelType=OptionPricingModelType,OptionStyle=OptionStyle,
             Indicators=NS(OptionPricingModelType=OptionPricingModelType),
             QLOptionPriceModel=_RouteFactory,TimeStepsBinomial=100,Symbol=NS(Empty=NS(ID=NS(OptionStyle=OptionStyle.American))),
             AnalyticEuropeanEngine=lambda p:_EngineRoute("BlackScholes",0,p))
        c.GenericEngines={name:(lambda p,n,name=name:_EngineRoute(name,n,p)) for name in TREE_IDS}
        c.GetOptionPriceModel=lambda t:self._invoke(STATIC_PROVIDER,c,t)
        c.QLOptionPriceModelProvider=NS(TimeStepsBinomial=100,Instance=NS(
            GetOptionPriceModel=lambda s,t=rt.MISSING:self._invoke(PROVIDER,c,s,t)))
        return c

    def option_provider(self,style,model=None):
        if type(style) is not OptionStyle or model is not None and type(model) is not OptionPricingModelType:
            raise ValueError("typed option style and model required")
        c=self._pricing_context()
        factory=self._invoke(PROVIDER,c,NS(ID=NS(OptionStyle=style)),model)
        return factory.route()

    def binomial_factory(self,name):
        c=self._pricing_context()
        return self._invoke(TREE_IDS[name],c).route()

    def constant_predicate(self,value):
        return self._invoke(CONSTANT,_reference_context(),value)

    def resolve_predicate(self,index,target,legs):
        if type(index) is not int or type(target) is not PredicateTargetValue:
            raise ValueError("typed reference index and target required")
        xs=tuple(legs)
        if any(type(p) is not OptionPosition or p.right is None for p in xs):
            raise ValueError("option legs required")
        c=_reference_context();c.Target=target;c._index=index
        return self._invoke(RESOLVE,c,rt.Seq(_position_view(p) for p in xs))

    def score(self,match):
        if type(match) is not OptionStrategyMatch:raise TypeError("port OptionStrategyMatch required")
        view,unmatched=_score_views(match)
        return self._invoke(SCORE,None,None,view,unmatched)

    def match_once(self,book,options=None):
        if type(book) is not OptionPositionCollection:raise TypeError("port OptionPositionCollection required")
        opts=options or OptionStrategyMatcherOptions()
        if type(opts) is not OptionStrategyMatcherOptions:raise TypeError("explicit typed options required")
        if type(opts.objective) is CountObjective:obj=_CountObjective(self)
        elif type(opts.objective) is UncoveredObjective:obj=_UncoveredObjective(opts.objective)
        else:raise ValueError("custom objectives outside integrated scope")
        from src.engine.leg_rules import (DefaultOptionPositionCollectionEnumerator,
            DescendingByLegCountOptionStrategyDefinitionEnumerator,IdentityOptionStrategyDefinitionEnumerator)
        if type(opts.positions) is not DefaultOptionPositionCollectionEnumerator or type(opts.ordering) not in (
          DescendingByLegCountOptionStrategyDefinitionEnumerator,IdentityOptionStrategyDefinitionEnumerator):
            raise ValueError("custom enumeration outside integrated scope")
        defs=tuple(opts.ordering.enumerate(opts.definitions))
        if any(type(d) is not OptionStrategyDefinition for d in defs):raise TypeError("typed definitions required")
        matcher=OptionStrategyMatcher(opts)
        def exposure(d):
            return tuple(-sum(x.quantity for x in d.legs if x.right==r)-max(0,d.underlying*sign)
                         for r,sign in [("C",1),("P",-1)])
        c=NS(Options=NS(Definitions=defs,
            CoveredShortsFirstDefinitions=tuple(sorted(defs,key=lambda d:max(exposure(d))>0)),
            BalancedLegsFirstDefinitions=tuple(sorted(defs,key=lambda d:any(exposure(d)))),
            ObjectiveFunction=obj), _marginFunction=None,
            UncoveredShortQuantityOptionStrategyMatchObjectiveFunction=_UncoveredObjective)
        def match(definitions,positions):
            result=matcher._run(definitions,positions)
            return result,result.remaining
        c.Match=match
        c.GetMinimumUncoveredQuantity=lambda pos:common_9.cs_9947dddc6391_4_GetMinimumUncoveredQuantity(
           NS(Math=NS(Max=max),OptionRight=OptionRight),_BookViews(pos))
        return self._invoke(MATCH,c,book)

    def absolute_risk_ordering(self,book):
        # Native nonempty iterator is unfinished and can emit partial results
        # before throwing. Deliberately fail atomically rather than pass partial
        # risk-ranked data into the offline matcher.
        if type(book) is not OptionPositionCollection:raise TypeError("typed book required")
        if len(book):raise NotImplementedError("upstream AbsoluteRisk iterator explicitly incomplete")
        return ()
