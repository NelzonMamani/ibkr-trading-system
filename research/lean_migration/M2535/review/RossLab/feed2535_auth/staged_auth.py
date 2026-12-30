"""Offline opt-in LEAN GetAccessToken catch-filter repair only.

Not a live brokerage implementation or permission to connect. Explicit context
dependencies required; prior generated source remains immutable.
"""
from third_party.lean.structured import runtime as rt

def cs_95040317b6d6_7_GetAccessToken(ctx, cancellationToken):
    with ctx._lock:
        if ctx._tokenCredentials != None and ctx.DateTime.UtcNow < ctx._tokenExpiresAt:
            return ctx._tokenCredentials
        if ctx._authenticationFailed:
            raise rt.construct(ctx, 'InvalidOperationException', 'LeanOAuthTokenHandler.' + rt.render('GetAccessToken', '') + ': Authentication failed, waiting for it to recover.')
        retryCount = 0
        while retryCount <= ctx.MaxRetryCount:
            try:
                return ctx.RequestAccessToken()
            except Exception as ex:
                if retryCount < ctx.MaxRetryCount:
                    if cancellationToken.WaitHandle.WaitOne(ctx.RetryInterval):
                        raise rt.construct(ctx, 'OperationCanceledException', 'LeanOAuthTokenHandler.' + rt.render('GetAccessToken', '') + ': Token fetch canceled during wait.', cancellationToken)
                else:
                    ctx._authenticationFailed = True
                    ctx.StartRecovery()
                    ctx.OnAuthenticationFailed(ex)
                    raise
            retryCount += 1
        raise rt.construct(ctx, 'InvalidOperationException', 'LeanOAuthTokenHandler.' + rt.render('GetAccessToken', '') + ': Unexpected state in token retry loop.')
