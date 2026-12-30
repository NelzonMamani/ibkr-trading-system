"""Optional native-scoped offline staging; no live brokerage or implicit patch."""
from third_party.lean.structured import runtime as rt
from datetime import datetime, timedelta
from decimal import Decimal
from functools import partial

exact_value_types=(bool,int,float,str,Decimal,datetime,timedelta)
def is_type(value, target):
    if value is None:
        return False
    if target in exact_value_types:
        return type(value) is target
    if not isinstance(target,type):
        raise TypeError("a resolved runtime type is required")
    return isinstance(value,target)

class OfTypeView:
    """Deferred, repeatable enumeration over Seq, not a copy at query creation."""
    def __init__(self,source,target):
        if not isinstance(target,type):
            raise TypeError("a resolved runtime type is required")
        self.source=source
        self.target=target
    def __iter__(self):
        return (v for v in self.source if is_type(v,self.target))
    @property
    def OfType(self):
        return GenericBinding(self)
    def ToList(self):
        return rt.Seq(self)
    ToArray=ToList
    def Single(self,predicate=None):
        values=(x for x in self if predicate is None or predicate(x))
        try:
            first=next(values)
        except StopIteration:
            raise ValueError("no matching element") from None
        try:
            next(values)
        except StopIteration:
            return first
        raise ValueError("multiple matching elements")
    def FirstOrDefault(self,predicate=None):
        return next((x for x in self if predicate is None or predicate(x)),None)
    def Any(self,predicate=None):
        return next((True for x in self if predicate is None or predicate(x)), False)
    @property
    def Count(self):
        return self.ToList().Count
    def __getattr__(self,name):
        # Generated translator's existing Seq operators are eager; retain its
        # conventions beyond the explicitly lazy OfType view.
        if name.startswith("_") or not hasattr(rt.Seq,name):
            raise AttributeError(name)
        return getattr(self.ToList(),name)

class GenericBinding:
    def __init__(self,source):
        self.source=source
    def __getitem__(self,target):
        return partial(OfTypeView,self.source,target)

def cs_8cce60ba5600_5_Single(ctx, predicate):
    if predicate == None:
        raise rt.construct(ctx, 'ArgumentNullException', 'predicate')
    return ctx.GetExportedValues[rt.typeof(ctx, 'T')]().Single(predicate)

def cs_8cce60ba5600_12_GetExportedValues(ctx):
    try:
        with ctx._exportedValuesLockObject:
            if ((_cs1 := ctx._exportedValues.TryGetValue(rt.typeof(ctx, 'T'))), (values := _cs1[1]), _cs1[0])[-1]:
                return OfTypeView(values, rt.typeof(ctx, 'T'))
            values = ctx._compositionContainer.GetExportedValues[rt.typeof(ctx, 'T')]().ToList()
            ctx._exportedValues[rt.typeof(ctx, 'T')] = values
            return OfTypeView(values, rt.typeof(ctx, 'T'))
    except rt.typeof(ctx, 'ReflectionTypeLoadException') as err:
        for exception in err.LoaderExceptions:
            ctx.Log.Error(exception)
        raise

def cs_56fcfd194501_2_HandleAlgorithmError(ctx, job, algorithm, err):
    rt.maybe(ctx.AlgorithmHandlers.DataFeed, lambda _bound: _bound.Exit())
    if ctx.AlgorithmHandlers.Results != None:
        message = 'Runtime Error: ' + rt.render(err.Message, '')
        if ((_cs1 := ctx.TryGetOutOfMemoryErrorDetails(job, algorithm, err)), (outOfMemoryDetails := _cs1[1]), _cs1[0])[-1]:
            message += outOfMemoryDetails
        ctx.Log.Trace('Engine.Run(): Sending runtime error to user...')
        ctx.AlgorithmHandlers.Results.LogMessage(message)
        stackTrace = err.Message if job.Language == ctx.Language.Python else err.ToString()
        ctx.AlgorithmHandlers.Results.RuntimeError(message, stackTrace)
        ctx.SystemHandlers.Api.SetAlgorithmStatus(job.AlgorithmId, ctx.AlgorithmStatus.RuntimeError, rt.render(message, '') + ' Stack Trace: ' + rt.render(stackTrace, ''))

def cs_56fcfd194501_3_TryGetOutOfMemoryErrorDetails(ctx, job, algorithm, err):
    details = None
    if not is_type(err, ctx.OutOfMemoryException):
        return (False, details)
    details = ctx.Invariant(' The algorithm exhausted its ' + rt.render(job.RamAllocation, '') + 'MB of RAM.')
    if algorithm != None:
        try:
            details += ctx.Invariant(' State: ' + rt.render(algorithm.Securities.Count, '') + ' securities, ' + rt.render(algorithm.SubscriptionManager.Count, '') + ' subscriptions, ' + rt.render(algorithm.UniverseManager.Count, '') + ' universes.')
        except rt.typeof(ctx, 'Exception') as stateException:
            ctx.Log.Error(stateException)
    details += rt.add(rt.add(' Common causes: universe/subscription count too high for the allocated RAM; unbounded buffers such as rolling windows,', ' consolidators or accumulated history results. Fixes: reduce universe size/subscriptions, use coarser resolutions,'), ' or bound buffers.')
    return (True, details)
    return (None, details)

def cs_47b289b76d18_7_Fetch(ctx, key):

    def _cs1(s):
        if ((_cs2 := ctx.LeanData.TryParsePath(key)), (symbol := _cs2[1]), (date := _cs2[2]), (resolution := _cs2[3]), (tickType := _cs2[4]), (dataType := _cs2[5]), _cs2[0])[-1]:
            if symbol.SecurityType == ctx.SecurityType.Base:
                if not ctx._customDataDownloadError:
                    ctx._customDataDownloadError = True
                    ctx.Log.Trace('DownloaderDataProvider.Get(): custom data is not supported, requested: ' + rt.render(symbol, ''))
                return
            try:
                entry = ctx._marketHoursDatabase.GetEntry(symbol.ID.Market, symbol, symbol.SecurityType)
            except Exception:
                if ctx._marketHoursWarning.TryAdd(symbol, symbol):
                    ctx.Log.Trace('DownloaderDataProvider.Get(): failed to find market hours for ' + rt.render(symbol, '') + ', skipping')
                return
            dataTimeZone = entry.DataTimeZone
            exchangeTimeZone = entry.ExchangeHours.TimeZone
            endTimeUtcLimit = ctx.DateTime.UtcNow.Date.AddDays(-1)
            if resolution < ctx.Resolution.Hour:
                startTimeUtc = date.ConvertToUtc(dataTimeZone)
                endTimeUtc = date.AddDays(1).ConvertToUtc(dataTimeZone)
                if endTimeUtc > endTimeUtcLimit:
                    return
            else:
                endTimeUtc = endTimeUtcLimit
                try:
                    if symbol.SecurityType == ctx.SecurityType.Crypto:
                        startTimeUtc = type(date)(2009, 1, 1)
                    elif symbol.SecurityType.IsOption() and symbol.SecurityType != ctx.SecurityType.FutureOption:
                        startTimeUtc = type(date)(date.Year, 1, 1)
                        endTimeUtc = startTimeUtc.AddYears(1)
                    else:
                        startTimeUtc = symbol.ID.Date
                except rt.typeof(ctx, 'InvalidOperationException'):
                    startTimeUtc = ctx.Time.Start
                if startTimeUtc < ctx.Time.Start:
                    startTimeUtc = ctx.Time.Start
                if endTimeUtc > endTimeUtcLimit:
                    endTimeUtc = endTimeUtcLimit
            try:
                if dataType == rt.typeof(ctx, 'OptionUniverse'):
                    processingDate = date.ConvertToUtc(dataTimeZone)
                    ctx.UniverseExtensions.RunUniverseDownloader(ctx._dataDownloader.GetDataDownloader(dataType), rt.construct(ctx, 'DataUniverseDownloaderGetParameters', symbol, processingDate, processingDate.AddDays(1), entry.ExchangeHours))
                    return
                writer = None
                getParams = rt.construct(ctx, 'DataDownloaderGetParameters', symbol, resolution, startTimeUtc, endTimeUtc, tickType)
                downloaderDataParameters = getParams.GetDataDownloaderParameterForAllMappedSymbols(ctx._mapFileProvider, exchangeTimeZone)
                downloadedData = ctx.GetDownloadedData(downloaderDataParameters, symbol, exchangeTimeZone, dataTimeZone, dataType)
                for dataPerSymbol in downloadedData:
                    if writer == None:
                        writer = rt.construct(ctx, 'LeanDataWriter', resolution, symbol, ctx.Globals.DataFolder, tickType, mapSymbol=True, dataCacheProvider=ctx._dataCacheProvider)
                    writer.Write(dataPerSymbol)
            except rt.typeof(ctx, 'Exception') as e:
                ctx.Log.Error(e)
    return ctx.DownloadOnce(key, _cs1)
