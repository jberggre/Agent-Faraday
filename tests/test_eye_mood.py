from faraday_ops.eye_mood import MoodBoard


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def make() -> tuple[MoodBoard, Clock]:
    clock = Clock()
    return MoodBoard(clock=clock), clock


def test_the_most_urgent_fresh_mood_wins():
    board, _ = make()
    board.report("daemon", "working")
    board.report("console", "listening")
    assert board.current() == "working"
    board.report("console", "alert")
    assert board.current() == "alert"


def test_a_silent_source_stops_counting_after_30_seconds():
    board, clock = make()
    board.report("daemon", "alert")
    clock.t = 31.0
    board.report("console", "idle")
    assert board.current() == "idle"


def test_no_sources_is_idle():
    board, _ = make()
    assert board.current() == "idle"


def test_pleased_and_concerned_fall_back_to_idle():
    board, clock = make()
    board.report("console", "pleased")
    clock.t = 3.9
    assert board.current() == "pleased"
    clock.t = 4.1
    assert board.current() == "idle"

    board.report("daemon", "concerned", at=10.0)
    clock.t = 17.9
    assert board.current() == "concerned"
    clock.t = 18.1
    assert board.current() == "idle"


def test_an_expired_transient_does_not_outrank_a_live_mood():
    board, clock = make()
    board.report("daemon", "concerned")
    board.report("console", "listening")
    clock.t = 9.0
    assert board.current() == "listening"


def test_sleeping_needs_every_source_asleep():
    board, _ = make()
    board.report("console", "sleeping")
    board.report("daemon", "idle")
    assert board.current() == "idle"
    board.report("daemon", "sleeping")
    assert board.current() == "sleeping"


def test_legacy_names_map():
    board, _ = make()
    board.report("console", "coding")
    assert board.sources()["console"][0] == "working"
    board.report("console", "thermal_alert")
    assert board.current() == "alert"
    board.report("console", "verifying_code")
    assert board.current() == "working"
    board.report("console", "print_complete")
    assert board.current() == "pleased"


def test_unknown_moods_are_ignored():
    board, _ = make()
    board.report("console", "working")
    board.report("console", "ecstatic")
    board.report("other", "nonsense")
    assert board.current() == "working"
    assert set(board.sources()) == {"console"}
