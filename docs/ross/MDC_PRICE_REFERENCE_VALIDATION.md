# Ross P01 percentage change in MDC V6

Engine 1 compares the fresh last trade with the previous regular session close. It evaluates the 10% threshold before display rounding. The historical reference is supplied by the collector's exchange calendar. It is never the open or an after-hours trade.

The generated collector checks live feed type, request time, trade time, last-price receipt and trade timestamp receipt separately from volume. A fresh price with stale volume can establish the gain pillar. It cannot establish volume, RVOL, complete selection or execution permission.

During the final minute before scheduled capture, up to five ranked contracts can use the normal daily-history request queue. Warm-up stops issuing requests 20 seconds before capture. It shares the three-second pacing and four-request limit. A late launch continues with normal collection. The collector retains original request IDs and times. A prepared history does not replace a new comparison when display or local TWS comparison is configured.

At rotation the per-connection cache carries only the previous session's price bar into the next archive. The lookup includes the New York trading date, previous session date, ticker and contract ID. A reconnect or new trading day requires new evidence. A current daily reference takes precedence. A price-only record cannot supply ADV20. Both generated replay and chart packages use the same Engine 1 selection code. The V5 source and original archives stay unchanged.

## Offline comparison

The 64 V5 intervals from run abb86b0678 contained 20,596 recorded Engine 1 top-five decisions. Re-evaluation in time order retained 11,126 passes. Of 9,019 unknown gains, 6,248 became measurable with independent last-price timing and 881 more used an earlier completed daily receipt. Of those 7,129 measurements, 7,112 passed and 17 failed. The stricter clock check withheld 451 former passes because the last price preceded the latest trade timestamp. The final counts were 18,238 passes, 17 failures and 2,341 unknown. No row became selected. This experiment reused only existing measurements and did not simulate additional warm-up responses. Counts are repeated observations, not distinct symbols or trades.

The build checks a synthetic preparation queue, package parity and a stale-volume price case. Unit tests cover the threshold, feed faults, reference identity and expiry. A live V6 session is still needed to measure preparation coverage.
