"""Offline opt-in corrected provider type tests."""
from third_party.lean.structured import runtime as rt

def cs_0020bba4e8a6_17_GetUniverseProvider(ctx, securityType):
    if not isinstance(ctx._dataQueueHandler, rt.typeof(ctx, 'IDataQueueUniverseProvider')) or (ctx._dataQueueHandler is not None and isinstance(ctx._dataQueueHandler, rt.typeof(ctx, 'DataQueueHandlerManager')) and (ctx._dataQueueHandler.HasUniverseProvider == False)):
        raise rt.construct(ctx, 'NotSupportedException', 'The DataQueueHandler does not support ' + rt.render(securityType, '') + '.')
    return rt.cast(ctx, 'IDataQueueUniverseProvider', ctx._dataQueueHandler)

def cs_b4ff5281604f_2_FromConfiguration(ctx, composer, researchMode=rt.MISSING):
    if researchMode is rt.MISSING:
        researchMode = False
    mapFileProvider, factorFileProvider, dataProvider = ctx.InitializeAuxiliaryDataProviders()
    setupHandlerTypeName = ctx.Config.Get('setup-handler', 'ConsoleSetupHandler')
    transactionHandlerTypeName = ctx.Config.Get('transaction-handler', 'BacktestingTransactionHandler')
    realTimeHandlerTypeName = ctx.Config.Get('real-time-handler', 'BacktestingRealTimeHandler')
    dataFeedHandlerTypeName = ctx.Config.Get('data-feed-handler', 'FileSystemDataFeed')
    resultHandlerTypeName = ctx.Config.Get('result-handler', 'BacktestingResultHandler')
    objectStoreTypeName = ctx.Config.Get('object-store', 'LocalObjectStore')
    dataPermissionManager = ctx.Config.Get('data-permission-manager', 'DataPermissionManager')
    dataMonitor = ctx.Config.Get('data-monitor', 'QuantConnect.Data.DataMonitor')
    result = rt.construct(ctx, 'LeanEngineAlgorithmHandlers', composer.GetExportedValueByTypeName[rt.typeof(ctx, 'IResultHandler')](resultHandlerTypeName), composer.GetExportedValueByTypeName[rt.typeof(ctx, 'ISetupHandler')](setupHandlerTypeName), composer.GetExportedValueByTypeName[rt.typeof(ctx, 'IDataFeed')](dataFeedHandlerTypeName), composer.GetExportedValueByTypeName[rt.typeof(ctx, 'ITransactionHandler')](transactionHandlerTypeName), composer.GetExportedValueByTypeName[rt.typeof(ctx, 'IRealTimeHandler')](realTimeHandlerTypeName), mapFileProvider, factorFileProvider, dataProvider, composer.GetExportedValueByTypeName[rt.typeof(ctx, 'IObjectStore')](objectStoreTypeName), composer.GetExportedValueByTypeName[rt.typeof(ctx, 'IDataPermissionManager')](dataPermissionManager), ctx.Globals.LiveMode, researchMode, composer.GetExportedValueByTypeName[rt.typeof(ctx, 'IDataMonitor')](dataMonitor))
    result.FactorFileProvider.Initialize(result.MapFileProvider, result.DataProvider)
    result.MapFileProvider.Initialize(result.DataProvider)
    if isinstance(result.DataProvider, rt.typeof(ctx, 'ApiDataProvider')) and (not isinstance(result.FactorFileProvider, rt.typeof(ctx, 'LocalZipFactorFileProvider')) or not isinstance(result.MapFileProvider, rt.typeof(ctx, 'LocalZipMapFileProvider'))):
        raise rt.construct(ctx, 'ArgumentException', rt.add('The ' + rt.render(rt.typeof(ctx, 'ApiDataProvider'), '') + ' can only be used with ' + rt.render(rt.typeof(ctx, 'LocalZipFactorFileProvider'), ''), ' and ' + rt.render(rt.typeof(ctx, 'LocalZipMapFileProvider'), '') + ", please update 'config.json'"))
    ctx.FundamentalService.Initialize(result.DataProvider, ctx.Globals.LiveMode)
    return result
