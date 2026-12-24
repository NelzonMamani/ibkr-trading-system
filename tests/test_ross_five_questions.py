from tools.ross.five_questions import labels


def run(*path):
    return labels([(0,99,100,1)]+list(path),0,98)


def test_gap():
    assert run((2.1,103,104,1))==dict(room=None,rebound=None,defence=None)


def test_stream_change():
    assert run((1,103,104,2))['room'] is None


def test_rebound_then_fail():
    assert run((1,101,102,1),(2,98,99,1))==dict(room=False,rebound=True,defence=False)


def test_early_room():
    assert run((1,102,103,1),(2,98,99,1))==dict(room=True,rebound=True,defence=False)


def test_late_stop():
    assert run(*[(i,99,100,1) for i in range(1,6)],(6,98,99,1))==dict(room=False,rebound=False,defence=True)


def test_timeout():
    assert run(*[(i,99,100,1) for i in range(1,31)],(31,103,104,1))['room'] is False
