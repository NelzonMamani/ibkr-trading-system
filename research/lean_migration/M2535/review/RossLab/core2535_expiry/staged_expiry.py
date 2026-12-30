"""Opt-in correction of two generated futures expiry callbacks; no runtime mutation."""
from third_party.lean.structured import common_1,runtime as rt
def cs_1d7df8086264_1_FuturesExpiryDictionary(ctx):
    mapping=common_1.cs_1d7df8086264_1_FuturesExpiryDictionary(ctx)
    def ibovespa(time):
        market=ctx.Market.CME;symbol=ctx.Futures.Indices.USDDenominatedIbovespa
        holidays=ctx.FuturesExpiryUtilityFunctions.GetExpirationHolidays(market,symbol)
        while not ctx.FutureExpirationCycles.GJMQVZ.Contains(time.Month):time=time.AddMonths(1)
        wednesdays=rt.Seq(rt.construct(ctx,'DateTime',time.Year,time.Month,n) for n in ctx.Enumerable.Range(1,ctx.DateTime.DaysInMonth(time.Year,time.Month)) if rt.construct(ctx,'DateTime',time.Year,time.Month,n).DayOfWeek==ctx.DayOfWeek.Wednesday)
        dist=wednesdays.Select(lambda x:ctx.Math.Abs(15-x.Day)).ToList()
        closest=wednesdays.ElementAt(dist.index(dist.Min()))
        if holidays.Contains(closest) or not ctx.FuturesExpiryUtilityFunctions.NotHoliday(closest,holidays):closest=ctx.FuturesExpiryUtilityFunctions.AddBusinessDays(closest,1,holidays)
        return closest.Add(rt.construct(ctx,'TimeSpan',20,0,0))
    def cattle(time):
        market=ctx.Market.CME;symbol=ctx.Futures.Meats.FeederCattle
        holidays=ctx.FuturesExpiryUtilityFunctions.GetExpirationHolidays(market,symbol)
        while not ctx.FutureExpirationCycles.FHJKQUVX.Contains(time.Month):time=time.AddMonths(1)
        days=ctx.DateTime.DaysInMonth(time.Year,time.Month)
        thursdays=rt.Seq(rt.construct(ctx,'DateTime',time.Year,time.Month,n) for n in ctx.Enumerable.Range(1,days) if rt.construct(ctx,'DateTime',time.Year,time.Month,n).DayOfWeek==ctx.DayOfWeek.Thursday)
        last=rt.Seq(reversed(thursdays)).ElementAt(1 if time.Month==11 else 0)
        while not ctx.FuturesExpiryUtilityFunctions.NotHoliday(last,holidays) or not ctx.FuturesExpiryUtilityFunctions.NotPrecededByHoliday(last,holidays):last=last.AddDays(-7)
        return last
    mapping[ctx.Symbol.Create(ctx.Futures.Indices.USDDenominatedIbovespa,ctx.SecurityType.Future,ctx.Market.CME)]=ibovespa
    mapping[ctx.Symbol.Create(ctx.Futures.Meats.FeederCattle,ctx.SecurityType.Future,ctx.Market.CME)]=cattle
    return mapping
