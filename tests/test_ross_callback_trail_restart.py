"""Raised local thresholds survive disconnected SIM sessions, independently of native coverage."""

from test_ross_protective_bid import arm, at, tick
import pytest
from src.strategies.ross_momentum.three_engine_replay import ActiveTrading, Snapshot
from src.strategies.ross_momentum.protective_bid import ProtectiveBid


def rebind(account, w, t, stream=100005):
    return ProtectiveBid(
        account,
        w.key,
        entered=at(t),
        epoch=45,
        stream=stream,
        requested=at(t - 1),
        live_since=at(t - 0.25),
    )


@pytest.mark.parametrize("disk", [False, True])
def test_recovered_trail_is_never_reset_to_the_original_stop(tmp_path, disk):
    w = arm()
    assert w.raise_stop(872, at(2))
    a = w.account
    # Broker-style stop receipt still reports original 866. Local threshold is independent.
    snapshots = {w.key: Snapshot(w.stock, 1, 0, 1, 866, w.trade.fills.copy())}
    if disk:
        p = tmp_path / "checkpoint.json"
        digest = a.save_and_disconnect(p)
        resumed = ActiveTrading.restore(a.selection, None, p, digest, snapshots)
    else:
        resumed = ActiveTrading.resume_owned(a.selection, None, a.disconnect(), snapshots)
    with pytest.raises(ValueError):
        rebind(resumed, w, 1)
    new = rebind(resumed, w, 3)
    assert new.stop == 872 and not new.raise_stop(870, at(4))
    assert not w.on_callback(tick(4), now=at(4))
    assert not new.on_callback(tick(3, stream_id=100005, requested_utc=at(2).isoformat()), now=at(4))
    r = new.on_callback(
        tick(5, value="8.71", stream_id=100005, requested_utc=at(2).isoformat()), now=at(5)
    )
    assert r["stop_cents"] == 872 and r["owned"] == r["covered"] == 1
    assert not r["fill_inferred"] and r["phase"] == "DRAIN"


def test_resubscription_retires_old_watch():
    w = arm()
    assert w.raise_stop(870, at(1))
    new = rebind(w.account, w, 2)
    assert not w.raise_stop(873, at(3))
    assert not w.on_callback(tick(3), now=at(3))
    assert new.stop == 870
    with pytest.raises(ValueError):
        rebind(w.account, w, 4, 100004)
    assert new.raise_stop(871, at(4))
