"""Offline exact option contract parser repair."""
from third_party.lean.structured import runtime as rt

def cs_6b64ef3eb61d_12_FindOptionContracts(ctx, underlyingSymbol, expectedOptionTicker):
    symbols = rt.construct(ctx, 'List<Symbol>')
    url = rt.add('https://www.quantconnect.com/api/v2/theocc/series-search?symbolType=U&symbol=', underlyingSymbol.Value)
    if not ((_cs1 := ctx.TryDownload(url)), (fileContent := _cs1[1]), (statusCode := _cs1[2]), _cs1[0])[-1]:
        raise rt.construct(ctx, 'WebException', 'Failed to download the ' + rt.render(expectedOptionTicker, '') + ' option chain from the OCC. Status code: ' + rt.render(rt.coalesce(rt.maybe(statusCode, lambda _bound: _bound.ToString()), lambda: 'none'), ''))
    lines = fileContent.Split(rt.Seq(['\r\n']), ctx.StringSplitOptions.None_).Skip(7)
    expectedOptionTicker = expectedOptionTicker.LazyToUpper()
    optionStyle = underlyingSymbol.SecurityType.DefaultOptionStyle()
    for line in lines:
        fields = line.Split('\t')
        ticker = fields[0].Trim()
        if ticker != expectedOptionTicker:
            continue
        expiryDate = rt.construct(ctx, 'DateTime', fields[2].ToInt32(), fields[3].ToInt32(), fields[4].ToInt32())
        strike = rt.numeric.Decimal.Parse(rt.add(rt.add(fields[5], '.'), fields[6]))
        for right in fields[7].Trim().Split(' '):
            targetRight = None
            if right.Equals('C', ctx.StringComparison.OrdinalIgnoreCase):
                targetRight = ctx.OptionRight.Call
            elif right.Equals('P', ctx.StringComparison.OrdinalIgnoreCase):
                targetRight = ctx.OptionRight.Put
            if rt.has_optional(targetRight):
                symbols.Add(ctx.Symbol.CreateOption(underlyingSymbol, expectedOptionTicker, underlyingSymbol.ID.Market, optionStyle, rt.optional_value(targetRight), strike, expiryDate))
    return symbols
