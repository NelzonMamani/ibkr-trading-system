"""Scoped offline repairs for three generated LEAN method identities."""
from third_party.lean.structured import runtime as rt


def cs_502eee25324a_2__storage(ctx):
    # The generated generic Dictionary constructor drops its CLR comparer semantics.
    # Require an explicit bounded case-insensitive adapter rather than silently using Map.
    return ctx.CaseInsensitiveStorage()


def cs_a5581e774ad9_5_TryGetCallbackCommand(ctx, payload):
    deserialized = ctx.CaseInsensitiveStorage()
    try:
        if not rt.String.IsNullOrEmpty(payload):
            for kv in ctx.JObject.Parse(payload):
                deserialized[kv.Key] = kv.Value
    except Exception as err:
        ctx.Log.Error(err, "Payload: '" + rt.render(payload, '') + "'")
        return None
    _, ident = deserialized.TryGetValue('id')
    _, typ = deserialized.TryGetValue('$type')
    # CLR JToken.ToString and the literal string.Empty are separate types in Python.
    ident = '' if ident is None else rt.String._text(ident)
    typ = '' if typ is None else rt.String._text(typ)
    return rt.set_field(rt.set_field(rt.set_field(rt.construct(ctx, 'CallbackCommand'),
                                               'Id', ident), 'Type', typ), 'Payload', payload)


def cs_e028a3b7e60e_1_StatisticNames(ctx):
    # Map exposes LINQ Select over key/value pairs but not OrderBy.
    return ctx.StatisticsIndices.Select(lambda kvp: kvp).OrderBy(lambda kvp: kvp.Value).Select(lambda kvp: kvp.Key).ToArray()
