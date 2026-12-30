"""Offline patch for generated string keyword length, no automatic dispatch."""
from third_party.lean.structured import runtime as rt
def cs_2a9f29328919_3_GetMethodName(ctx, exceptionMessage):
    forKeyword = 'for '
    forIndex = exceptionMessage.IndexOfInvariant(forKeyword)
    if forIndex == -1:
        return exceptionMessage.Trim()
    methodNameStart = rt.add(forIndex, len(forKeyword))
    colonIndex = exceptionMessage.IndexOf(':', methodNameStart)
    methodName = exceptionMessage.Substring(methodNameStart, colonIndex - methodNameStart) if colonIndex > methodNameStart else exceptionMessage.Substring(methodNameStart)
    return methodName.Trim()
