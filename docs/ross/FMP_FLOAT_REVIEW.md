# Ross P01 optional FMP float comparison

The read-only observation_float.capture worker checks ROSS_FMP_API_KEY in its process environment. Leave it unset to disable this integration. Configure the key locally before starting an updated collector that imports this worker. Keep keys out of Git, archives, command history and chat. A running collector does not reload this change.

When one primary receipt is usable and Yahoo is unavailable, the worker can make one HTTPS request to the FMP stable shares-float endpoint. It sends the key in the apikey header and follows no redirects. A three-second socket timeout applies. This can add latency to the background float worker. Verify endpoint entitlement and request limits before enabling it.

The observer compares the current New York date to the provider date, checks symbol and integer floatShares against outstandingShares, then applies the existing 30-second pair window, 2% disagreement rule and 20M precision checks. Date labels cannot establish when an issuer last updated the underlying float. Distinct endpoints can share upstream data.

Inspect float_comparisons for comparison_provider FMP, alternative, state and any yahoo_issue. No FMP response becomes a primary receipt. Agreement remains review-only. Measure availability, response time, age and disagreements on the actual collector before changing selection authority.
