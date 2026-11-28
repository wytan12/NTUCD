from utils.conflict_guard import ConflictGuard


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def make():
    clock = FakeClock()
    return ConflictGuard(alert_after=90, reset_after=60, clock=clock), clock


def test_restart_overlap_stays_quiet():
    guard, clock = make()
    for t in (0, 2, 5):
        clock.t = t
        assert guard.record() is False


def test_persistent_conflict_alerts_once():
    guard, clock = make()
    results = []
    for t in range(0, 300, 30):  # PTB backs off to ~30s between retries
        clock.t = t
        results.append(guard.record())
    assert results.count(True) == 1
    assert results.index(True) == 3  # first record at >= 90s


def test_quiet_gap_starts_a_new_streak():
    guard, clock = make()
    for t in (0, 30, 60, 90):
        clock.t = t
        guard.record()
    clock.t = 1000  # long quiet gap, e.g. next day's restart
    assert guard.record() is False
    assert guard.streak_seconds() == 0
