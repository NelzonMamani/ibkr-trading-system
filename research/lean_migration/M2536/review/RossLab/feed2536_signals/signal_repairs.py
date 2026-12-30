"""M2536 isolated source-contract signal lifetime repairs. No live transport is provided.
Native differential is pending for these exact methods; do not activate.
Numerai response ownership intentionally follows native source (not declared using).
"""
from contextlib import ExitStack
from third_party.lean.structured import runtime as rt

def cs_870ebaccbdfa_11_SendPositions(ctx, message):
    with rt.construct(ctx, 'StringContent', message, ctx.Encoding.UTF8, 'application/json') as httpMessage:
        httpMessage.Headers.Add('X-AppId', 'OPA1N90E71')
        ctx.HttpClient.DefaultRequestHeaders.Authorization = rt.construct(ctx, 'System.Net.Http.Headers.AuthenticationHeaderValue', 'Bearer', ctx._apiKey)
        with ExitStack() as lifetime:
            response = lifetime.enter_context(ctx.HttpClient.PostAsync(ctx.Destination, httpMessage).Result)
            responseObject = response.Content.ReadFromJsonAsync[rt.typeof(ctx, 'C2Response')]().Result
            debuggingMessage = ' | Message=' + rt.render(message, '') if ctx.Logging.Log.DebuggingEnabled else rt.String.Empty
            if not response.IsSuccessStatusCode:
                ctx._algorithm.Error('Collective2 API returned the following errors: ' + rt.render(rt.String.Join(',', ctx.PrintErrors(responseObject.ResponseStatus.Errors)), '') + rt.render(debuggingMessage, ''))
                return False
            elif responseObject.Results.Count > 0:
                ctx._algorithm.Debug('Collective2: NewSignals=' + rt.render(rt.String.Join(',', responseObject.Results[0].NewSignals), '') + ' | CanceledSignals=' + rt.render(rt.String.Join(',', responseObject.Results[0].CanceledSignals), '') + rt.render(debuggingMessage, ''))
            return True

def cs_4f529739b573_6_SendPositions(ctx, positions):
    positionsStream = rt.construct(ctx, 'MemoryStream')
    with rt.construct(ctx, 'StreamWriter', positionsStream) as writer:
        writer.Write(positions)
        writer.Flush()
        positionsStream.Position = 0
        with ExitStack() as lifetime:
            file = lifetime.enter_context(rt.construct(ctx, 'StreamContent', positionsStream))
            model = lifetime.enter_context(rt.construct(ctx, 'StringContent', ctx._model))
            submissionName = lifetime.enter_context(rt.construct(ctx, 'StringContent', ctx._submissionName))
            comment = lifetime.enter_context(rt.construct(ctx, 'StringContent', ctx._comment))
            httpMessage = lifetime.enter_context(rt.append(rt.append(rt.append(rt.append(rt.construct(ctx, 'MultipartFormDataContent'), model, 'model'), submissionName, 'label'), comment, 'comment'), file, 'file', 'submission.csv'))
            response = lifetime.enter_context(ctx.HttpClient.PostAsync(ctx._destination, httpMessage).Result)
            if response.StatusCode == ctx.System.Net.HttpStatusCode.Locked or response.StatusCode == ctx.System.Net.HttpStatusCode.Forbidden:
                responseContent = response.Content.ReadAsStringAsync().Result
                parsedResponseContent = ctx.JObject.Parse(responseContent)
                ctx._algorithm.Error('CrunchDAO API returned code: ' + rt.render(parsedResponseContent['code'], '') + ' message:' + rt.render(parsedResponseContent['message'], ''))
                return False
            if not response.IsSuccessStatusCode:
                ctx._algorithm.Error('CrunchDAO API returned HttpRequestException ' + rt.render(response.StatusCode, ''))
                return False
            return True

def cs_4ce46b5674fa_7_SendPositions(ctx, positions):
    authQuery = 'query($filename: String!\n                  $modelId: String) {\n              submissionUploadSignalsAuth(filename: $filename\n                                        modelId: $modelId) {\n                    filename\n                    url\n                }\n            }'
    arguments = rt.SimpleNamespace(filename=ctx._fileName, modelId=ctx._modelId)
    argumentsMessage = ctx.JsonConvert.SerializeObject(arguments)
    with rt.construct(ctx, 'StringContent', argumentsMessage, ctx.Encoding.UTF8, 'application/json') as variables:
        with ExitStack() as lifetime:
            query = lifetime.enter_context(rt.construct(ctx, 'StringContent', authQuery, ctx.Encoding.UTF8, 'application/json'))
            httpMessage = rt.append(rt.append(rt.construct(ctx, 'MultipartFormDataContent'), query, 'query'), variables, 'variables')
            authRequest = lifetime.enter_context(rt.construct(ctx, 'HttpRequestMessage', ctx.HttpMethod.Post, ctx._destination))
            authRequest.Headers.Add('Accept', 'application/json')
            authRequest.Headers.Add('Authorization', 'Token ' + rt.render(ctx._publicId, '') + '$' + rt.render(ctx._secretId, ''))
            authRequest.Content = httpMessage
            response = ctx.HttpClient.SendAsync(authRequest).Result
            responseContent = response.Content.ReadAsStringAsync().Result
            if not response.IsSuccessStatusCode:
                ctx._algorithm.Error('Numerai API returned HttpRequestException ' + rt.render(response.StatusCode, ''))
                return False
            parsedResponseContent = ctx.JObject.Parse(responseContent)
            if not parsedResponseContent['data']['submissionUploadSignalsAuth'].HasValues:
                ctx._algorithm.Error('Numerai API returned the following errors: ' + rt.render(rt.String.Join(',', parsedResponseContent['errors']), ''))
                return False
            putUrl = rt.construct(ctx, 'Uri', rt.cast(ctx, 'string', parsedResponseContent['data']['submissionUploadSignalsAuth']['url']))
            submissionFileName = rt.cast(ctx, 'string', parsedResponseContent['data']['submissionUploadSignalsAuth']['filename'])
            positionsStream = rt.construct(ctx, 'MemoryStream')
            writer = lifetime.enter_context(rt.construct(ctx, 'StreamWriter', positionsStream))
            writer.Write(positions)
            writer.Flush()
            positionsStream.Position = 0
            putRequest = lifetime.enter_context(rt.set_field(rt.construct(ctx, 'HttpRequestMessage', ctx.HttpMethod.Put, putUrl), 'Content', rt.construct(ctx, 'StreamContent', positionsStream)))
            ctx._ = ctx.HttpClient.SendAsync(putRequest).Result
            createQuery = 'mutation($filename: String!\n                     $modelId: String\n                     $triggerId: String) {\n                createSignalsSubmission(filename: $filename\n                                        modelId: $modelId\n                                        triggerId: $triggerId\n                                        source: "numerapi") {\n                    id\n                    firstEffectiveDate\n                }\n            }'
            createArguments = rt.SimpleNamespace(filename=submissionFileName, modelId=ctx._modelId)
            createArgumentsMessage = ctx.JsonConvert.SerializeObject(createArguments)
            submissionQuery = lifetime.enter_context(rt.construct(ctx, 'StringContent', createQuery, ctx.Encoding.UTF8, 'application/json'))
            submissionVariables = lifetime.enter_context(rt.construct(ctx, 'StringContent', createArgumentsMessage, ctx.Encoding.UTF8, 'application/json'))
            submissionMessage = rt.append(rt.append(rt.construct(ctx, 'MultipartFormDataContent'), submissionQuery, 'query'), submissionVariables, 'variables')
            submissionRequest = lifetime.enter_context(rt.construct(ctx, 'HttpRequestMessage', ctx.HttpMethod.Post, ctx._destination))
            submissionRequest.Headers.Add('Authorization', 'Token ' + rt.render(ctx._publicId, '') + '$' + rt.render(ctx._secretId, ''))
            submissionRequest.Content = submissionMessage
            submissionResponse = ctx.HttpClient.SendAsync(submissionRequest).Result
            submissionResponseContent = submissionResponse.Content.ReadAsStringAsync().Result
            if not submissionResponse.IsSuccessStatusCode:
                ctx._algorithm.Error('Numerai API returned HttpRequestException ' + rt.render(submissionResponseContent, ''))
                return False
            parsedSubmissionResponseContent = ctx.JObject.Parse(submissionResponseContent)
            if not parsedSubmissionResponseContent['data']['createSignalsSubmission'].HasValues:
                ctx._algorithm.Error('Numerai API returned the following errors: ' + rt.render(rt.String.Join(',', parsedSubmissionResponseContent['errors']), ''))
                return False
            return True

def cs_3dc56c40e479_5_Stamp(ctx, csv, algorithm):
    try:
        contentPairs = rt.Seq([rt.construct(ctx, 'KeyValuePair<string, string>', 'collectionCid', ctx._collectionCid), rt.construct(ctx, 'KeyValuePair<string, string>', 'data', csv), rt.construct(ctx, 'KeyValuePair<string, string>', 'storeStampedFile', str(ctx._storeStampedFile)), rt.construct(ctx, 'KeyValuePair<string, string>', 'idempotent', str(ctx._idempotent))])
        with rt.construct(ctx, 'FormUrlEncodedContent', contentPairs) as httpContent:
            with ExitStack() as lifetime:
                request = lifetime.enter_context(rt.set_field(rt.construct(ctx, 'HttpRequestMessage', ctx.HttpMethod.Post, ctx._stampApiUrl), 'Content', httpContent))
                request.Headers.Authorization = rt.construct(ctx, 'AuthenticationHeaderValue', 'Bearer', ctx._apiKey)
                response = lifetime.enter_context(ctx.HttpClient.SendAsync(request).Result)
                body = response.Content.ReadAsStringAsync().Result
                if not response.IsSuccessStatusCode:
                    algorithm.Error('vBase API returned ' + rt.render(response.StatusCode, '') + '. Body: ' + rt.render(body, ''))
                    return False
                return True
    except rt.typeof(ctx, 'Exception') as e:
        algorithm.Error('vBase signal export failed: ' + rt.render(e.Message, ''))
        return False
