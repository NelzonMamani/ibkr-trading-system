"""M2535 opt-in migration replacements. No automatic patching, broker I/O or execution activation."""
from third_party.lean.structured import runtime as rt
class AsciiCaseDictionary(rt.Map):
    """The ticker keys native tests cover are ASCII; unsupported comparer space fails visibly."""
    @staticmethod
    def _key(value):
        if not isinstance(value,str) or not value.isascii():
            raise ValueError('ASCII ticker key required by staged map')
        return value.upper()
    def Add(self,k,v):
        key=self._key(k)
        if key in self:raise KeyError(k)
        super().Add(key,v)
    def TryGetValue(self,k):
        if k is None:raise ValueError('null ticker')
        if isinstance(k,str) and not k.isascii():
            # Reject instead of claiming invariant culture parity.
            raise ValueError('ASCII ticker key required by staged map')
        return super().TryGetValue(self._key(k))
def generic_engine(ctx,type_id,*args):
    return ctx.GenericEngines[type_id](*args)
def cs_08c6c0738c6b_12_CanSubmitOrder(ctx, security, order):
    def IsOrderSizeLargeEnough(price):
        return not security.SymbolProperties.MinimumOrderSize.HasValue or order.AbsoluteQuantity * price > security.SymbolProperties.MinimumOrderSize
    quantityIsValid = True
    _cs1 = order
    if isinstance((limitOrder := _cs1), rt.typeof(ctx, 'LimitOrder')):
        quantityIsValid &= IsOrderSizeLargeEnough(limitOrder.LimitPrice)
        price = limitOrder.LimitPrice
    elif isinstance(_cs1, rt.typeof(ctx, "MarketOrder")):
        if not security.HasData:
            message = rt.construct(ctx, 'BrokerageMessageEvent', ctx.BrokerageMessageType.Warning, 'NotSupported', ctx.Messages.DefaultBrokerageModel.NoDataForSymbol)
            return (False, message)
        price = security.AskPrice if order.Direction == ctx.OrderDirection.Buy else security.BidPrice
        quantityIsValid &= IsOrderSizeLargeEnough(price)
    elif isinstance((stopLimitOrder := _cs1), rt.typeof(ctx, 'StopLimitOrder')):
        while True:
            price = stopLimitOrder.LimitPrice
            quantityIsValid &= IsOrderSizeLargeEnough(stopLimitOrder.LimitPrice)
            if not quantityIsValid:
                break
            quantityIsValid &= IsOrderSizeLargeEnough(stopLimitOrder.StopPrice)
            price = stopLimitOrder.StopPrice
            break
    elif isinstance((stopMarketOrder := _cs1), rt.typeof(ctx, 'StopMarketOrder')):
        if security.Symbol.SecurityType != ctx.SecurityType.CryptoFuture:
            message = rt.construct(ctx, 'BrokerageMessageEvent', ctx.BrokerageMessageType.Warning, 'NotSupported', ctx.Messages.BinanceBrokerageModel.UnsupportedOrderTypeWithLinkToSupportedTypes(ctx.BaseApiEndpoint, order, security))
            return (False, message)
        quantityIsValid &= IsOrderSizeLargeEnough(stopMarketOrder.StopPrice)
        price = stopMarketOrder.StopPrice
    elif True:
        message = rt.construct(ctx, 'BrokerageMessageEvent', ctx.BrokerageMessageType.Warning, 'NotSupported', ctx.Messages.DefaultBrokerageModel.UnsupportedOrderType(ctx, order, rt.Seq([ctx.OrderType.StopMarket, ctx.OrderType.StopLimit, ctx.OrderType.Market, ctx.OrderType.Limit])))
        return (False, message)
    if not quantityIsValid:
        message = rt.construct(ctx, 'BrokerageMessageEvent', ctx.BrokerageMessageType.Warning, 'NotSupported', ctx.Messages.DefaultBrokerageModel.InvalidOrderSize(security, order.Quantity, price))
        return (False, message)
    if security.Type != ctx.SecurityType.Crypto and security.Type != ctx.SecurityType.CryptoFuture:
        message = rt.construct(ctx, 'BrokerageMessageEvent', ctx.BrokerageMessageType.Warning, 'NotSupported', ctx.Messages.DefaultBrokerageModel.UnsupportedSecurityType(ctx, security))
        return (False, message)
    if not isinstance(order.TimeInForce, rt.typeof(ctx, "GoodTilCanceledTimeInForce")):
        message = rt.construct(ctx, 'BrokerageMessageEvent', ctx.BrokerageMessageType.Warning, 'NotSupported', ctx.Messages.DefaultBrokerageModel.UnsupportedTimeInForce(ctx, order))
        return (False, message)
    if not ((_cs2 := ctx.CanSubmitContingentOrder(security, order)), (message := _cs2[1]), _cs2[0])[-1]:
        return (False, message)
    return (((_cs3 := ctx.Base.CanSubmitOrder(security, order)), (message := _cs3[1]), _cs3[0])[-1], message)

    return (None, message)

def cs_8f5b7749ae05_8_CanSubmitOrder(ctx, security, order):
    if not ((_cs1 := ctx.ValidateContingentOrdersNotSupported(order)), (message := _cs1[1]), _cs1[0])[-1]:
        return (False, message)
    if (security.Type != ctx.SecurityType.Crypto and security.Type != ctx.SecurityType.CryptoFuture) and security.Type != ctx.SecurityType.Base:
        message = rt.construct(ctx, 'BrokerageMessageEvent', ctx.BrokerageMessageType.Warning, 'NotSupported', ctx.Messages.DefaultBrokerageModel.UnsupportedSecurityType(ctx, security))
        return (False, message)
    _cs2 = order
    if isinstance(_cs2, rt.typeof(ctx, "StopLimitOrder")) or isinstance(_cs2, rt.typeof(ctx, "StopMarketOrder")) or isinstance(_cs2, rt.typeof(ctx, "LimitOrder")) or (isinstance(_cs2, rt.typeof(ctx, "MarketOrder"))):
        quantityIsValid = ctx.IsOrderSizeLargeEnough(security, ctx.Math.Abs(order.Quantity))
    elif True:
        message = rt.construct(ctx, 'BrokerageMessageEvent', ctx.BrokerageMessageType.Warning, 'NotSupported', ctx.Messages.DefaultBrokerageModel.UnsupportedOrderType(ctx, order, rt.Seq([ctx.OrderType.StopMarket, ctx.OrderType.StopLimit, ctx.OrderType.Market, ctx.OrderType.Limit])))
        return (False, message)
    if not quantityIsValid:
        message = rt.construct(ctx, 'BrokerageMessageEvent', ctx.BrokerageMessageType.Warning, 'NotSupported', ctx.Messages.DefaultBrokerageModel.InvalidOrderQuantity(security, order.Quantity))
        return (False, message)
    if not isinstance(order.TimeInForce, rt.typeof(ctx, "GoodTilCanceledTimeInForce")):
        message = rt.construct(ctx, 'BrokerageMessageEvent', ctx.BrokerageMessageType.Warning, 'NotSupported', ctx.Messages.DefaultBrokerageModel.UnsupportedTimeInForce(ctx, order))
        return (False, message)
    return (((_cs3 := ctx.Base.CanSubmitOrder(security, order)), (message := _cs3[1]), _cs3[0])[-1], message)
    return (None, message)

def cs_136ca45aeb03_8_CanSubmitOrder(ctx, security, order):
    if not ((_cs1 := ctx.ValidateContingentOrdersNotSupported(order)), (message := _cs1[1]), _cs1[0])[-1]:
        return (False, message)
    if not ((_cs2 := ctx.IsValidOrderSize(security, order.Quantity)), (message := _cs2[1]), _cs2[0])[-1]:
        return (False, message)
    message = None
    if not ctx._supportedOrderTypes.Contains(order.Type):
        message = rt.construct(ctx, 'BrokerageMessageEvent', ctx.BrokerageMessageType.Warning, 'NotSupported', ctx.Messages.DefaultBrokerageModel.UnsupportedOrderType(ctx, order, ctx._supportedOrderTypes))
        return (False, message)
    if order.Type == ctx.OrderType.StopMarket or order.Type == ctx.OrderType.StopLimit:
        if not security.HasData:
            message = rt.construct(ctx, 'BrokerageMessageEvent', ctx.BrokerageMessageType.Warning, 'NotSupported', ctx.Messages.DefaultBrokerageModel.NoDataForSymbol)
            return (False, message)
        stopPrice = rt.maybe(rt.as_type(order, rt.typeof(ctx, 'StopMarketOrder')), lambda _bound: _bound.StopPrice)
        if stopPrice is None:
            stopPrice = rt.maybe(rt.as_type(order, rt.typeof(ctx, 'StopLimitOrder')), lambda _bound: _bound.StopPrice)
        _cs3 = order.Direction
        if _cs3 == ctx.OrderDirection.Sell:
            if stopPrice is not None and stopPrice > security.BidPrice:
                message = rt.construct(ctx, 'BrokerageMessageEvent', ctx.BrokerageMessageType.Warning, 'NotSupported', ctx.Messages.FTXBrokerageModel.TriggerPriceTooHigh)
        elif _cs3 == ctx.OrderDirection.Buy:
            if stopPrice is not None and stopPrice < security.AskPrice:
                message = rt.construct(ctx, 'BrokerageMessageEvent', ctx.BrokerageMessageType.Warning, 'NotSupported', ctx.Messages.FTXBrokerageModel.TriggerPriceTooLow)
        if message != None:
            return (False, message)
    if security.Type != ctx.SecurityType.Crypto:
        message = rt.construct(ctx, 'BrokerageMessageEvent', ctx.BrokerageMessageType.Warning, 'NotSupported', ctx.Messages.DefaultBrokerageModel.UnsupportedSecurityType(ctx, security))
        return (False, message)
    return (((_cs4 := ctx.Base.CanSubmitOrder(security, order)), (message := _cs4[1]), _cs4[0])[-1], message)
    return (None, message)

def cs_113ff9b0e2cb_1_GetBrokerageName(ctx, brokerageModel):
    model = brokerageModel
    if isinstance(brokerageModel, rt.typeof(ctx, 'BrokerageModelPythonWrapper')):
        model = rt.as_type(brokerageModel, rt.typeof(ctx, 'BrokerageModelPythonWrapper')).GetModel()
    _cs1 = model
    if isinstance(_cs1, rt.typeof(ctx, "AlpacaBrokerageModel")):
        return ctx.BrokerageName.Alpaca
    elif isinstance(_cs1, rt.typeof(ctx, 'InteractiveBrokersBrokerageModel')):
        return ctx.BrokerageName.InteractiveBrokersBrokerage
    elif isinstance(_cs1, rt.typeof(ctx, 'TradierBrokerageModel')):
        return ctx.BrokerageName.TradierBrokerage
    elif isinstance(_cs1, rt.typeof(ctx, 'OandaBrokerageModel')):
        return ctx.BrokerageName.OandaBrokerage
    elif isinstance(_cs1, rt.typeof(ctx, 'FxcmBrokerageModel')):
        return ctx.BrokerageName.FxcmBrokerage
    elif isinstance(_cs1, rt.typeof(ctx, 'BitfinexBrokerageModel')):
        return ctx.BrokerageName.Bitfinex
    elif isinstance(_cs1, rt.typeof(ctx, 'BinanceUSBrokerageModel')):
        return ctx.BrokerageName.BinanceUS
    elif isinstance(_cs1, rt.typeof(ctx, 'BinanceBrokerageModel')):
        return ctx.BrokerageName.Binance
    elif isinstance(_cs1, rt.typeof(ctx, 'GDAXBrokerageModel')):
        return ctx.BrokerageName.GDAX
    elif isinstance(_cs1, rt.typeof(ctx, 'CoinbaseBrokerageModel')):
        return ctx.BrokerageName.Coinbase
    elif isinstance(_cs1, rt.typeof(ctx, 'AlphaStreamsBrokerageModel')):
        return ctx.BrokerageName.AlphaStreams
    elif isinstance(_cs1, rt.typeof(ctx, 'ZerodhaBrokerageModel')):
        return ctx.BrokerageName.Zerodha
    elif isinstance(_cs1, rt.typeof(ctx, 'AxosClearingBrokerageModel')):
        return ctx.BrokerageName.Axos
    elif isinstance(_cs1, rt.typeof(ctx, 'TradingTechnologiesBrokerageModel')):
        return ctx.BrokerageName.TradingTechnologies
    elif isinstance(_cs1, rt.typeof(ctx, 'SamcoBrokerageModel')):
        return ctx.BrokerageName.Samco
    elif isinstance(_cs1, rt.typeof(ctx, 'KrakenBrokerageModel')):
        return ctx.BrokerageName.Kraken
    elif isinstance(_cs1, rt.typeof(ctx, 'ExanteBrokerageModel')):
        return ctx.BrokerageName.Exante
    elif isinstance(_cs1, rt.typeof(ctx, 'FTXUSBrokerageModel')):
        return ctx.BrokerageName.FTXUS
    elif isinstance(_cs1, rt.typeof(ctx, 'FTXBrokerageModel')):
        return ctx.BrokerageName.FTX
    elif isinstance(_cs1, rt.typeof(ctx, 'WolverineBrokerageModel')):
        return ctx.BrokerageName.Wolverine
    elif isinstance(_cs1, rt.typeof(ctx, 'TDAmeritradeBrokerageModel')):
        return ctx.BrokerageName.TDAmeritrade
    elif isinstance(_cs1, rt.typeof(ctx, 'RBIBrokerageModel')):
        return ctx.BrokerageName.RBI
    elif isinstance(_cs1, rt.typeof(ctx, 'BybitBrokerageModel')):
        return ctx.BrokerageName.Bybit
    elif isinstance(_cs1, rt.typeof(ctx, 'EzeBrokerageModel')):
        return ctx.BrokerageName.Eze
    elif isinstance(_cs1, rt.typeof(ctx, 'TradeStationBrokerageModel')):
        return ctx.BrokerageName.TradeStation
    elif isinstance(_cs1, rt.typeof(ctx, "QuantBridgeBrokerageModel")):
        return ctx.BrokerageName.QuantBridge
    elif isinstance(_cs1, rt.typeof(ctx, "CharlesSchwabBrokerageModel")):
        return ctx.BrokerageName.CharlesSchwab
    elif isinstance(_cs1, rt.typeof(ctx, "TastytradeBrokerageModel")):
        return ctx.BrokerageName.Tastytrade
    elif isinstance(_cs1, rt.typeof(ctx, "WebullBrokerageModel")):
        return ctx.BrokerageName.Webull
    elif isinstance(_cs1, rt.typeof(ctx, "PublicBrokerageModel")):
        return ctx.BrokerageName.Public
    elif isinstance(_cs1, rt.typeof(ctx, 'BloombergFixBrokerageModel')):
        return ctx.BrokerageName.BloombergFix
    elif isinstance(_cs1, rt.typeof(ctx, "ClearStreetBrokerageModel")):
        return ctx.BrokerageName.ClearStreet
    elif isinstance(_cs1, rt.typeof(ctx, "EtoroBrokerageModel")):
        return ctx.BrokerageName.Etoro
    elif isinstance(_cs1, rt.typeof(ctx, 'DefaultBrokerageModel')):
        return ctx.BrokerageName.Default
    elif True:
        raise rt.construct(ctx, 'ArgumentOutOfRangeException', 'brokerageModel', brokerageModel, None)

def cs_708b01027479_7_CanSubmitOrder(ctx, security, order):
    if not ((_cs1 := ctx.ValidateContingentOrdersNotSupported(order)), (message := _cs1[1]), _cs1[0])[-1]:
        return (False, message)
    if not ((_cs2 := ctx.IsValidOrderSize(security, order.Quantity)), (message := _cs2[1]), _cs2[0])[-1]:
        return (False, message)
    if security.Type != ctx.SecurityType.Crypto:
        message = rt.construct(ctx, 'BrokerageMessageEvent', ctx.BrokerageMessageType.Warning, 'NotSupported', ctx.Messages.DefaultBrokerageModel.UnsupportedSecurityType(ctx, security))
        return (False, message)
    if not ctx._supportedOrderTypes.Contains(order.Type):
        message = rt.construct(ctx, 'BrokerageMessageEvent', ctx.BrokerageMessageType.Warning, 'NotSupported', ctx.Messages.DefaultBrokerageModel.UnsupportedOrderType(ctx, order, ctx._supportedOrderTypes))
        return (False, message)
    if order.Properties is not None and isinstance(order.Properties, rt.typeof(ctx, 'KrakenOrderProperties')) and (isinstance(order.Properties.ConditionalOrder, rt.typeof(ctx, "MarketOrder"))):
        message = rt.construct(ctx, 'BrokerageMessageEvent', ctx.BrokerageMessageType.Warning, 'NotSupported', ctx.Messages.KrakenBrokerageModel.UnsupportedConditionalMarketOrder)
        return (False, message)
    return (((_cs3 := ctx.Base.CanSubmitOrder(security, order)), (message := _cs3[1]), _cs3[0])[-1], message)
    return (None, message)

def cs_5d497de0542c_3_CanSubmitOrder(ctx, security, order):
    if not ((_cs1 := ctx.ValidateContingentOrdersNotSupported(order)), (message := _cs1[1]), _cs1[0])[-1]:
        return (False, message)
    if not ((_cs2 := ctx._supportedOrderTypesBySecurityType.TryGetValue(security.Type)), (supportedOrderTypes := _cs2[1]), _cs2[0])[-1]:
        message = rt.construct(ctx, 'BrokerageMessageEvent', ctx.BrokerageMessageType.Warning, 'NotSupported', ctx.Messages.DefaultBrokerageModel.UnsupportedSecurityType(ctx, security))
        return (False, message)
    if not supportedOrderTypes.Contains(order.Type):
        message = rt.construct(ctx, 'BrokerageMessageEvent', ctx.BrokerageMessageType.Warning, 'NotSupported', ctx.Messages.DefaultBrokerageModel.UnsupportedOrderType(ctx, order, supportedOrderTypes))
        return (False, message)
    if (not ctx._marketOrderDayTimeInForceLogged and order.Type == ctx.OrderType.Market) and (not isinstance(order.TimeInForce, rt.typeof(ctx, "DayTimeInForce"))):
        ctx._marketOrderDayTimeInForceLogged = True
        ctx.Log.Trace('WebullBrokerageModel.CanSubmitOrder: Market orders support only Day TIF, which is set automatically by the brokerage.')
    if security.Type == ctx.SecurityType.Option or security.Type == ctx.SecurityType.IndexOption:
        if order.Direction == ctx.OrderDirection.Sell and (not isinstance(order.TimeInForce, rt.typeof(ctx, "DayTimeInForce"))):
            message = rt.construct(ctx, 'BrokerageMessageEvent', ctx.BrokerageMessageType.Warning, 'NotSupported', ctx.Messages.WebullBrokerageModel.InvalidTimeInForceForOptionSellOrder(order))
            return (False, message)
    if order.Properties is not None and isinstance(order.Properties, rt.typeof(ctx, 'WebullOrderProperties')) and (order.Properties.OutsideRegularTradingHours == True):
        if not security.Type == ctx.SecurityType.Equity:
            message = rt.construct(ctx, 'BrokerageMessageEvent', ctx.BrokerageMessageType.Warning, 'NotSupported', ctx.Messages.WebullBrokerageModel.OutsideRegularTradingHoursNotSupportedForSecurityType(security))
            return (False, message)
        if order.Type == ctx.OrderType.Market:
            message = rt.construct(ctx, 'BrokerageMessageEvent', ctx.BrokerageMessageType.Warning, 'NotSupported', ctx.Messages.WebullBrokerageModel.MarketOrdersNotSupportedOutsideRegularTradingHours())
            return (False, message)
    return (((_cs3 := ctx.Base.CanSubmitOrder(security, order)), (message := _cs3[1]), _cs3[0])[-1], message)
    return (None, message)

def cs_bb274d030b24_7_CanSubmitOrder(ctx, security, order):
    if not ((_cs1 := ctx.ValidateContingentOrdersNotSupported(order)), (message := _cs1[1]), _cs1[0])[-1]:
        return (False, message)
    if security.Type != ctx.SecurityType.CryptoFuture:
        message = rt.construct(ctx, 'BrokerageMessageEvent', ctx.BrokerageMessageType.Warning, 'NotSupported', ctx.Messages.DefaultBrokerageModel.UnsupportedSecurityType(ctx, security))
        return (False, message)
    _cs2 = order
    if isinstance(_cs2, rt.typeof(ctx, "StopLimitOrder")) or isinstance(_cs2, rt.typeof(ctx, "StopMarketOrder")) or isinstance(_cs2, rt.typeof(ctx, "LimitOrder")) or (isinstance(_cs2, rt.typeof(ctx, "MarketOrder"))):
        quantityIsValid = ((_cs3 := ctx.IsValidOrderSize(security, ctx.Math.Abs(order.Quantity))), (message := _cs3[1]), _cs3[0])[-1]
    elif True:
        message = rt.construct(ctx, 'BrokerageMessageEvent', ctx.BrokerageMessageType.Warning, 'NotSupported', ctx.Messages.DefaultBrokerageModel.UnsupportedOrderType(ctx, order, rt.Seq([ctx.OrderType.StopMarket, ctx.OrderType.StopLimit, ctx.OrderType.Market, ctx.OrderType.Limit])))
        return (False, message)
    return (quantityIsValid, message)
    return (None, message)

def cs_e4cfc930bcef_0__indexExchange(ctx):
    return rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(rt.append(AsciiCaseDictionary(), 'SPX', ctx.Market.CBOE), 'NDX', 'NASDAQ'), 'VIX', ctx.Market.CBOE), 'SPXW', ctx.Market.CBOE), 'NQX', 'NASDAQ'), 'VIXW', ctx.Market.CBOE), 'RUT', 'RUSSELL'), 'BKX', 'PHLX'), 'BXD', ctx.Market.CBOE), 'BXM', ctx.Market.CBOE), 'BXN', ctx.Market.CBOE), 'BXR', ctx.Market.CBOE), 'CLL', ctx.Market.CBOE), 'COR1M', ctx.Market.CBOE), 'COR1Y', ctx.Market.CBOE), 'COR30D', ctx.Market.CBOE), 'COR3M', ctx.Market.CBOE), 'COR6M', ctx.Market.CBOE), 'COR9M', ctx.Market.CBOE), 'DJX', ctx.Market.CBOE), 'DUX', ctx.Market.CBOE), 'DVS', ctx.Market.CBOE), 'DXL', ctx.Market.CBOE), 'EVZ', ctx.Market.CBOE), 'FVX', ctx.Market.CBOE), 'GVZ', ctx.Market.CBOE), 'HGX', 'PHLX'), 'MID', 'PSE'), 'MIDG', ctx.Market.CBOE), 'MIDV', ctx.Market.CBOE), 'MRUT', 'RUSSELL'), 'NYA', 'PSE'), 'NYFANG', 'NYSE'), 'NYXBT', 'NYSE'), 'OEX', ctx.Market.CBOE), 'OSX', 'PHLX'), 'OVX', ctx.Market.CBOE), 'XDA', 'PHLX'), 'XDB', 'PHLX'), 'XEO', ctx.Market.CBOE), 'XMI', 'PSE'), 'XNDX', 'NASDAQ'), 'XSP', ctx.Market.CBOE), 'BRR', ctx.Market.CME), 'BRTI', ctx.Market.CME), 'CEX', ctx.Market.CBOE), 'COMP', 'NASDAQ'), 'DJCIAGC', ctx.Market.CME), 'DJCICC', ctx.Market.CME), 'DJCIGC', ctx.Market.CME), 'DJCIGR', ctx.Market.CME), 'DJCIIK', ctx.Market.CME), 'DJCIKC', ctx.Market.CME), 'DJCISB', ctx.Market.CME), 'DJCISI', ctx.Market.CME), 'DJR', ctx.Market.CBOE), 'DRG', 'PSE'), 'PUT', ctx.Market.CBOE), 'RUA', 'RUSSELL'), 'RUI', 'RUSSELL'), 'RVX', ctx.Market.CBOE), 'SET', ctx.Market.CBOE), 'SGX', ctx.Market.CBOE), 'SKEW', ctx.Market.CBOE), 'SPSIBI', 'PSE'), 'SVX', ctx.Market.CBOE), 'TNX', ctx.Market.CBOE), 'TYX', ctx.Market.CBOE), 'UKX', 'ISE'), 'UTY', 'PHLX'), 'VIF', ctx.Market.CBOE), 'VIN', ctx.Market.CBOE), 'VIX1D', ctx.Market.CBOE), 'VIX1Y', ctx.Market.CBOE), 'VIX3M', ctx.Market.CBOE), 'VIX6M', ctx.Market.CBOE), 'VIX9D', ctx.Market.CBOE), 'VOLI', 'NASDAQ'), 'VPD', ctx.Market.CBOE), 'VPN', ctx.Market.CBOE), 'VVIX', ctx.Market.CBOE), 'VWA', ctx.Market.CBOE), 'VWB', ctx.Market.CBOE), 'VXD', ctx.Market.CBOE), 'VXN', ctx.Market.CBOE), 'VXO', ctx.Market.CBOE), 'VXSLV', ctx.Market.CBOE), 'VXTH', ctx.Market.CBOE), 'VXTLT', ctx.Market.CBOE), 'XAU', 'PHLX'), 'DJI', ctx.Market.CME), 'DWCPF', ctx.Market.CME), 'UTIL', ctx.Market.CME), 'DAX', ctx.Market.EUREX), 'DXY', 'NYBOT'), 'RLS', ctx.Market.CBOE), 'SMLG', 'PSE'), 'SPGSCI', ctx.Market.CME), 'VAF', ctx.Market.CBOE), 'VRO', ctx.Market.CBOE), 'AEX', 'FTA'), 'DJINET', ctx.Market.CBOE), 'DTX', ctx.Market.CBOE), 'SP600', ctx.Market.CBOE), 'SPSV', 'PSE'), 'FTW5000', 'AMEX'), 'DWCF', 'PSE')

def cs_e4cfc930bcef_1__indexMarket(ctx):
    return rt.append(rt.append(rt.append(rt.append(rt.append(AsciiCaseDictionary(), 'HSI', ctx.Market.HKFE), 'KM', ctx.Market.KRX), 'N225', ctx.Market.OSE), 'SX5E', ctx.Market.EUREX), 'DAX', ctx.Market.EUREX)

def cs_8e07a6e31b6a_7_BinomialJarrowRudd(ctx):
    return rt.construct(ctx, 'QLOptionPriceModel', lambda process: generic_engine(ctx, 'JarrowRudd', process, ctx.QLOptionPriceModelProvider.TimeStepsBinomial))

def cs_8e07a6e31b6a_8_BinomialCoxRossRubinstein(ctx):
    return ctx.QLOptionPriceModelProvider.Instance.GetOptionPriceModel(ctx.Symbol.Empty, ctx.Indicators.OptionPricingModelType.BinomialCoxRossRubinstein)

def cs_8e07a6e31b6a_9_AdditiveEquiprobabilities(ctx):
    return rt.construct(ctx, 'QLOptionPriceModel', lambda process: generic_engine(ctx, 'AdditiveEQPBinomialTree', process, ctx.QLOptionPriceModelProvider.TimeStepsBinomial))

def cs_8e07a6e31b6a_10_BinomialTrigeorgis(ctx):
    return rt.construct(ctx, 'QLOptionPriceModel', lambda process: generic_engine(ctx, 'Trigeorgis', process, ctx.QLOptionPriceModelProvider.TimeStepsBinomial))

def cs_8e07a6e31b6a_11_BinomialTian(ctx):
    return rt.construct(ctx, 'QLOptionPriceModel', lambda process: generic_engine(ctx, 'Tian', process, ctx.QLOptionPriceModelProvider.TimeStepsBinomial))

def cs_8e07a6e31b6a_12_BinomialLeisenReimer(ctx):
    return rt.construct(ctx, 'QLOptionPriceModel', lambda process: generic_engine(ctx, 'LeisenReimer', process, ctx.QLOptionPriceModelProvider.TimeStepsBinomial))

def cs_8e07a6e31b6a_13_BinomialJoshi(ctx):
    return rt.construct(ctx, 'QLOptionPriceModel', lambda process: generic_engine(ctx, 'Joshi4', process, ctx.QLOptionPriceModelProvider.TimeStepsBinomial))

def cs_4468fafdef65_3_GetOptionPriceModel(ctx, symbol, pricingModelType=rt.MISSING):
    if pricingModelType is rt.MISSING:
        pricingModelType = None
    if rt.has_optional(pricingModelType):
        return ctx.GetOptionPriceModel(rt.optional_value(pricingModelType))
    return (lambda _cs1: ctx.GetOptionPriceModel(ctx.OptionPricingModelType.BinomialCoxRossRubinstein) if _cs1 == ctx.OptionStyle.American else ctx.GetOptionPriceModel(ctx.OptionPricingModelType.BlackScholes) if _cs1 == ctx.OptionStyle.European else rt.fail(rt.construct(ctx, 'ArgumentException', 'Invalid OptionStyle')) if True else rt.fail(ValueError('unmatched switch')))(symbol.ID.OptionStyle)

def cs_4468fafdef65_4_GetOptionPriceModel(ctx, pricingModelType):
    return (lambda _cs1: rt.construct(ctx, 'QLOptionPriceModel', lambda process: rt.construct(ctx, 'AnalyticEuropeanEngine', process), allowedOptionStyles=rt.Seq([ctx.OptionStyle.European])) if _cs1 == ctx.OptionPricingModelType.BlackScholes else rt.construct(ctx, 'QLOptionPriceModel', lambda process: generic_engine(ctx, 'CoxRossRubinstein', process, ctx.TimeStepsBinomial)) if _cs1 == ctx.OptionPricingModelType.BinomialCoxRossRubinstein else rt.fail(rt.construct(ctx, 'ArgumentException', 'Unsupported pricing model type: ' + rt.render(pricingModelType, ''))) if True else rt.fail(ValueError('unmatched switch')))(pricingModelType)

def cs_7377106a5603_2_Create(ctx, value):
    if isinstance(value, rt.typeof(ctx, 'DateTime')):
        return rt.construct(ctx, 'ConstantOptionStrategyLegPredicateReferenceValue<DateTime>', rt.cast(ctx, 'DateTime', value), ctx.PredicateTargetValue.Expiration)
    if isinstance(value, rt.typeof(ctx, 'decimal')):
        return rt.construct(ctx, 'ConstantOptionStrategyLegPredicateReferenceValue<decimal>', rt.cast(ctx, 'decimal', value), ctx.PredicateTargetValue.Strike)
    if isinstance(value, rt.typeof(ctx, 'OptionRight')):
        return rt.construct(ctx, 'ConstantOptionStrategyLegPredicateReferenceValue<OptionRight>', rt.cast(ctx, 'OptionRight', value), ctx.PredicateTargetValue.Right)
    raise rt.construct(ctx, 'NotSupportedException', '' if value is None else type(value).__name__ + ' is not supported.')

def cs_6e6473d3e342_1_Resolve(ctx, legs):
    if ctx._index >= legs.Count:
        raise rt.construct(ctx, 'InvalidOperationException', 'OptionStrategyLegPredicateReferenceValue[' + rt.render(ctx._index, '') + '] is unable to be resolved. Only ' + rt.render(legs.Count, '') + ' legs were provided.')
    if ctx._index < 0: raise IndexError(ctx._index)
    leg = legs[ctx._index]
    _cs1 = ctx.Target
    if _cs1 == ctx.PredicateTargetValue.Right:
        return leg.Right
    elif _cs1 == ctx.PredicateTargetValue.Strike:
        return leg.Strike
    elif _cs1 == ctx.PredicateTargetValue.Expiration:
        return leg.Expiration
    elif True:
        raise rt.construct(ctx, 'ArgumentOutOfRangeException')

def cs_2eb8e0ec87d0_0_ComputeScore(ctx, input, match, unmatched):
    value = rt.D('0')
    for strategy in match.Strategies:
        for leg in strategy.OptionLegs.Concat(strategy.UnderlyingLegs):
            value += leg.Quantity
    return value - unmatched.Count

REPLACEMENTS={
'cs_08c6c0738c6b_12_CanSubmitOrder': cs_08c6c0738c6b_12_CanSubmitOrder,
'cs_8f5b7749ae05_8_CanSubmitOrder': cs_8f5b7749ae05_8_CanSubmitOrder,
'cs_136ca45aeb03_8_CanSubmitOrder': cs_136ca45aeb03_8_CanSubmitOrder,
'cs_113ff9b0e2cb_1_GetBrokerageName': cs_113ff9b0e2cb_1_GetBrokerageName,
'cs_708b01027479_7_CanSubmitOrder': cs_708b01027479_7_CanSubmitOrder,
'cs_5d497de0542c_3_CanSubmitOrder': cs_5d497de0542c_3_CanSubmitOrder,
'cs_bb274d030b24_7_CanSubmitOrder': cs_bb274d030b24_7_CanSubmitOrder,
'cs_e4cfc930bcef_0__indexExchange': cs_e4cfc930bcef_0__indexExchange,
'cs_e4cfc930bcef_1__indexMarket': cs_e4cfc930bcef_1__indexMarket,
'cs_8e07a6e31b6a_7_BinomialJarrowRudd': cs_8e07a6e31b6a_7_BinomialJarrowRudd,
'cs_8e07a6e31b6a_8_BinomialCoxRossRubinstein': cs_8e07a6e31b6a_8_BinomialCoxRossRubinstein,
'cs_8e07a6e31b6a_9_AdditiveEquiprobabilities': cs_8e07a6e31b6a_9_AdditiveEquiprobabilities,
'cs_8e07a6e31b6a_10_BinomialTrigeorgis': cs_8e07a6e31b6a_10_BinomialTrigeorgis,
'cs_8e07a6e31b6a_11_BinomialTian': cs_8e07a6e31b6a_11_BinomialTian,
'cs_8e07a6e31b6a_12_BinomialLeisenReimer': cs_8e07a6e31b6a_12_BinomialLeisenReimer,
'cs_8e07a6e31b6a_13_BinomialJoshi': cs_8e07a6e31b6a_13_BinomialJoshi,
'cs_4468fafdef65_3_GetOptionPriceModel': cs_4468fafdef65_3_GetOptionPriceModel,
'cs_4468fafdef65_4_GetOptionPriceModel': cs_4468fafdef65_4_GetOptionPriceModel,
'cs_7377106a5603_2_Create': cs_7377106a5603_2_Create,
'cs_6e6473d3e342_1_Resolve': cs_6e6473d3e342_1_Resolve,
'cs_2eb8e0ec87d0_0_ComputeScore': cs_2eb8e0ec87d0_0_ComputeScore,
}
