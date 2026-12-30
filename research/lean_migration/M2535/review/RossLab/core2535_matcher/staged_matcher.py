"""Opt-in repaired native matcher local closure, no activation."""
from third_party.lean.structured import runtime as rt
def cs_9947dddc6391_2_MatchOnce(ctx, positions):
    def CannotImprove(score):
        return score >= 0 or (ctx.Options.ObjectiveFunction.GetType() == rt.typeof(ctx, 'UncoveredShortQuantityOptionStrategyMatchObjectiveFunction') and -score <= ctx.GetMinimumUncoveredQuantity(positions))

    bestMatch = ((_cs1 := ctx.Match(ctx.Options.Definitions, positions)), (bestUnmatched := _cs1[1]), _cs1[0])[-1]
    bestScore = ctx.Options.ObjectiveFunction.ComputeScore(positions, bestMatch, bestUnmatched)
    if CannotImprove(bestScore):
        return bestMatch
    candidateMatch = ((_cs2 := ctx.Match(ctx.Options.CoveredShortsFirstDefinitions, positions)), (candidateUnmatched := _cs2[1]), _cs2[0])[-1]
    candidateScore = ctx.Options.ObjectiveFunction.ComputeScore(positions, candidateMatch, candidateUnmatched)
    if candidateScore > bestScore:
        bestMatch = candidateMatch
        bestUnmatched = candidateUnmatched
        bestScore = candidateScore
    if CannotImprove(bestScore):
        return bestMatch
    candidateMatch = ((_cs3 := ctx.Match(ctx.Options.BalancedLegsFirstDefinitions, positions)), (candidateUnmatched := _cs3[1]), _cs3[0])[-1]
    candidateScore = ctx.Options.ObjectiveFunction.ComputeScore(positions, candidateMatch, candidateUnmatched)
    if candidateScore <= bestScore:
        return bestMatch
    if ((ctx._marginFunction != None and ((_cs4 := ctx._marginFunction.TryGetMaintenanceMargin(positions, bestMatch, bestUnmatched)), (bestMargin := _cs4[1]), _cs4[0])[-1]) and ((_cs5 := ctx._marginFunction.TryGetMaintenanceMargin(positions, candidateMatch, candidateUnmatched)), (candidateMargin := _cs5[1]), _cs5[0])[-1]) and candidateMargin > bestMargin:
        return bestMatch
    return candidateMatch

