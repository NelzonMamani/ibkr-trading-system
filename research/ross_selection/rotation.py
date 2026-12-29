"""One-for-one daily-history rotation, confined to existing standby slots."""
from .engine1_rvol import daily_basis, stamp
from .review import settings
from datetime import datetime, timezone
from decimal import InvalidOperation

def remember(api, day, records, prior, session):
    dates, close, _ = settings(day, prior, session)
    scope = api.epoch, day, tuple(dates)
    if getattr(api,"hist79_scope",None)!=scope:
        api.hist79_scope,api.hist79_seen=scope,set()
    for r in records:
        if r.get("kind")!="daily" or r.get("state")!="COMPLETE" or r.get("invalid"):
            continue
        try:
            t=stamp(r["requested_utc"])
            end=stamp(r["ended_utc"])
            data=daily_basis(r,dates)
            if (data and close<=t<=end==data[0] and
                    all(t<=stamp(b["received_utc"])<=end for b in r["items"] if b["date"] in dates)):
                api.hist79_seen.add((r["symbol"],int(r["con_id"])))
        except (ValueError,TypeError,KeyError,InvalidOperation):
            continue


def choose_daily(original,rank,rows,activity,known,reserved,*,calibration_reserved=True):
    if (calibration_reserved or original not in known or type(rank) is not int or
            not 6<=rank<=50 or not 6<=rows.get(original,0)<=50):
        return None
    candidates=[(-activity[k],r,k) for k,r in rows.items()
                if 6<=r<=50 and k not in known and k not in reserved and k!=original
                and k[0] not in ("SPY","QQQ") and k[1]>0 and activity[k]>0]
    return min(candidates)[2] if candidates else None


def alternative(api, contract, rank, leaders, scan, comparators, now):
    old=contract.symbol,contract.conId
    if (api.display_reader is not None or contract.conId not in api.prepared_ids
            or not hasattr(api,"hist79_scope") or old not in api.hist79_seen
            or api.hist79_scope[:2]!=(api.epoch,api.volume_meta["ny_date"])
            or not 0<=stamp(now)-stamp(scan)<=60_000_000 or comparators.exists()
            or contract.conId in api.display_symbols or old[0] in ("SPY","QQQ")):
        return None
    valid=[(r,c) for r,c in leaders if type(r) is int and 1<=r<=50 and type(c.conId) is int and c.conId>0]
    ranks={(c.symbol,c.conId):r for r,c in valid}
    if (len(ranks)!=len(valid) or len({k[0] for k in ranks})!=len(valid)
            or len({k[1] for k in ranks})!=len(valid)):
        return None
    used={(v["symbol"],v["con_id"]) for v in api.context.values() if v["kind"]=="daily"}
    used.update((c.symbol,c.conId) for k,c,_,_ in api.pending if k=="daily")
    used.update(k for k in ranks if k[1] in api.targets or k[1] in api.display_symbols)
    used.update(api.hist79_tried)
    candidate=choose_daily(old,rank,ranks,api.hist79_heat,api.hist79_seen,used,calibration_reserved=False)
    if candidate is None:
        return None
    return next((r,c) for r,c in valid if (c.symbol,c.conId)==candidate)
