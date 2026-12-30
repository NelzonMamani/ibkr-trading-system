"""Isolated M2536 provider and fake data queue source contracts.

No actual API access, data purchases, network timers or broker dependencies.
Independent native comparisons remain pending for these exact identities.
"""
from third_party.lean.structured import runtime as rt
from math import isfinite, isnan, copysign

def ratio(delta, seconds):
    if seconds == 0:
        return float('nan') if delta == 0 else copysign(float('inf'), delta)
    return delta / seconds

def fixed_one(value):
    if isnan(value): return 'NaN'
    if not isfinite(value): return '-Infinity' if value < 0 else 'Infinity'
    return ('-' if value < 0 else '') + format(abs(value), '08.1f')

def cs_8d9b92151a27_1_ApiDataProvider(ctx):
    ctx._unsupportedSecurityType = rt.HashSet([ctx.SecurityType.Future, ctx.SecurityType.FutureOption, ctx.SecurityType.Index, ctx.SecurityType.IndexOption])
    ctx._api = ctx.Composer.Instance.GetPart[rt.typeof(ctx, 'IApi')]()
    if rt.String.IsNullOrEmpty(ctx.Globals.OrganizationID):
        account = ctx._api.ReadAccount()
        ctx.Globals.OrganizationID = rt.maybe(account, lambda _bound: _bound.OrganizationId)
        ctx.Log.Trace("ApiDataProvider(): Will use organization Id '" + rt.render(ctx.Globals.OrganizationID, '') + "'.")
    ctx._dataPrices = ctx._api.ReadDataPrices(ctx.Globals.OrganizationID)
    organization = ctx._api.ReadOrganization(ctx.Globals.OrganizationID)
    for productItem in organization.Products.Where(lambda x: x.Type == ctx.ProductType.Data).SelectMany(lambda product: product.Items):
        if productItem.Id == 37:
            ctx._subscribedToUsaEquityMapAndFactorFiles = True
        elif productItem.Id == 137:
            ctx._subscribedToFutureMapAndFactorFiles = True
        elif productItem.Id == 172:
            ctx._subscribedToIndiaEquityMapAndFactorFiles = True
    if organization.DataAgreement.Signed:
        ctx.Log.Trace(rt.add(rt.add(rt.add(rt.add(rt.add(rt.add(rt.add(rt.add('ApiDataProvider(): Data Terms of Use has been signed. \r\n', ' Find full agreement at: ' + rt.render(ctx._dataPrices.AgreementUrl, '') + ' ' + '\r' + '\n'), '==========================================================================\r\n'), 'CLI API Access Agreement: On ' + ctx.FormatDateShort(organization.DataAgreement.SignedTime) + ' You Agreed:' + '\r' + '\n'), ' - Display or distribution of data obtained through CLI API Access is not permitted.  \r\n'), " - Data and Third Party Data obtained via CLI API Access can only be used for individual or internal employee's use.\r\n"), ' - Data is provided in LEAN format can not be manipulated for transmission or use in other applications. \r\n'), ' - QuantConnect is not liable for the quality of data received and is not responsible for trading losses. \r\n'), '=========================================================================='))
        ctx.Thread.Sleep(ctx.TimeSpan.FromSeconds(3))
    else:
        raise rt.construct(ctx, 'InvalidOperationException', 'ApiDataProvider(): Must agree to terms at ' + rt.render(ctx._dataPrices.AgreementUrl, '') + ', before using the ApiDataProvider')
    balance = organization.Credit.Balance
    if balance < ctx._purchaseLimit:
        if ctx._purchaseLimit != rt.numeric.Decimal.MaxValue:
            ctx.Log.Error(rt.add('ApiDataProvider(): Purchase limit is greater than balance.', ' Setting purchase limit to balance : ' + rt.render(balance, '')))
        ctx._purchaseLimit = balance

def cs_adff90c5a355_3_FakeDataQueue(ctx, dataAggregator, dataPointsPerSecondPerSymbol=rt.MISSING):
    if dataPointsPerSecondPerSymbol is rt.MISSING:
        dataPointsPerSecondPerSymbol = 500000
    ctx._aggregator = dataAggregator
    ctx._dataPointsPerSecondPerSymbol = dataPointsPerSecondPerSymbol
    mapFileProvider = ctx.Composer.Instance.GetPart[rt.typeof(ctx, 'IMapFileProvider')]()
    historyManager = ctx.Composer.Instance.GetPart[rt.typeof(ctx, 'HistoryProviderManager')]()
    if historyManager is not None and not isinstance(historyManager, rt.typeof(ctx, 'IHistoryProvider')):
        raise TypeError('HistoryProviderManager does not implement IHistoryProvider')
    if historyManager == None:
        historyManager = ctx.Composer.Instance.GetPart[rt.typeof(ctx, 'IHistoryProvider')]()
    optionChainProvider = rt.construct(ctx, 'LiveOptionChainProvider')
    optionChainProvider.Initialize(rt.construct(ctx, 'ChainProviderInitializeParameters', mapFileProvider, historyManager))
    ctx._optionChainProvider = optionChainProvider
    ctx._marketHoursDatabase = ctx.MarketHoursDatabase.FromDataFolder()
    ctx._symbolExchangeTimeZones = rt.construct(ctx, 'Dictionary<Symbol, TimeZoneOffsetProvider>')
    ctx._subscriptionManager = rt.construct(ctx, 'EventBasedDataQueueHandlerSubscriptionManager')
    ctx._subscriptionManager.SubscribeImpl += lambda s, t: True
    ctx._subscriptionManager.UnsubscribeImpl += lambda s, t: True
    ctx._timer = rt.set_field(rt.set_field(rt.set_field(rt.construct(ctx, 'Timer'), 'AutoReset', False), 'Enabled', True), 'Interval', 1000)
    lastCount = 0
    lastTime = ctx.DateTime.UtcNow

    def _cs1(sender, args):
        nonlocal lastCount, lastTime
        elapsed = ctx.DateTime.UtcNow - lastTime
        ticksPerSecond = ratio(ctx._count - lastCount, elapsed.total_seconds() if callable(getattr(elapsed, 'total_seconds', None)) else elapsed.TotalSeconds)
        ctx.Log.Trace(rt.add(rt.add(rt.add('TICKS PER SECOND:: ', fixed_one(ticksPerSecond)), ' ITEMS IN QUEUE:: '), 0))
        lastCount = ctx._count
        lastTime = ctx.DateTime.UtcNow
        ctx.PopulateQueue()
        try:
            ctx._timer.Reset()
        except rt.typeof(ctx, 'ObjectDisposedException'):
            pass
    ctx._timer.Elapsed += _cs1
