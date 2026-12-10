"""Fixed-grid, conditional approximation to the Clegg–Krauss spread model.

A log-price OLS hedge is held fixed. Filter z = permanent random walk + AR(1)
transient state. Profile out the common innovation scale for each grid point
and compare its BIC to a pure random walk. This is a research screen, without
the joint hedge MLE or calibrated likelihood-ratio test in the original paper.
"""
from math import log, sqrt
from statistics import fmean, linear_regression


def _step(state, z, phi, walk_share):
    # At the preceding observation the two posterior states sum exactly to z:
    # their variances are equal and their covariance is minus that variance.
    walk, transient, uncertainty = state
    walk_variance = uncertainty + walk_share
    trans_variance = phi**2 * uncertainty + 1 - walk_share
    covariance = -phi * uncertainty
    variance = walk_variance + trans_variance + 2*covariance
    error = z - walk - phi*transient
    gain = (walk_variance + covariance) / variance
    updated = (walk + gain*error, phi*transient + (1-gain)*error,
               max(0.0, walk_variance - gain**2 * variance))
    return updated, variance, error


def partial_scores(formation, outcomes):
    left, right = zip(*formation)
    fit = linear_regression(right, left)
    if fit.slope <= 0:
        return None
    residuals = [l - fit.intercept - fit.slope*r for l,r in formation]
    n = len(residuals)-1
    null_variance = fmean((b-a)**2 for a,b in zip(residuals,residuals[1:]))
    if null_variance <= 1e-16:
        return None
    # Compare profiled -2 log likelihoods (discard the same constants).
    # Common scale is estimated in both models. Two additional parameters
    # are the transient persistence and relative walk innovation variance.
    best = n*log(null_variance)
    selected = None
    for phi in (.1,.25,.5,.75,.9):
        for walk_share in (.05,.2,.4,.6,.8):
            state = (residuals[0],0.0,0.0)
            standardized_sse = log_det = 0.0
            for z in residuals[1:]:
                state, variance, error = _step(state, z, phi, walk_share)
                standardized_sse += error**2/variance
                log_det += log(variance)
            scale = standardized_sse/n
            if scale <= 1e-16:
                continue
            criterion = n*log(scale) + log_det + 2*log(n)
            if criterion < best:
                best = criterion
                selected = (state, phi, walk_share, scale)
    if selected is None:
        return None
    state, phi, walk_share, scale = selected
    transient_sd = sqrt(scale*(1-walk_share)/(1-phi**2))
    scores = []
    for l,r in outcomes:
        state, _, _ = _step(state, l-fit.intercept-fit.slope*r, phi, walk_share)
        scores.append(state[1]/transient_sd)
    return tuple(scores)
