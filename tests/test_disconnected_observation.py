"""The timing gate itself must be testable without loading Qt or the app."""
from tools.check_disconnected_window import responsive


def test_observation_rejects_early_exit_sparse_ticks_and_mid_run_stall():
    assert responsive(60.0, 1281, 0.06)
    assert responsive(59.0, 1000, 1.0)
    assert not responsive(58.99, 1281, 0.06)
    assert not responsive(60.0, 999, 0.08)
    assert not responsive(60.0, 1281, 1.01)
