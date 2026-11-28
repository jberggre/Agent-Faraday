from faraday_ops.workbench.reasoning import ReasoningStreamFilter, strip_reasoning
import time

from faraday_ops.workbench.reasoning import ReasoningStreamFilter as _Filter
from faraday_ops.workbench.reasoning import strip_reasoning as _strip


def test_strip_reasoning_plain_and_tag_cases():
    assert strip_reasoning("plain") == "plain"
    assert strip_reasoning("before <think>\nsecret\n</think> after") == "before  after"
    assert strip_reasoning("before <thinking>\nsecret\n</thinking> after") == "before  after"
    assert strip_reasoning("before <THINK>secret</THINK> after") == "before  after"
    assert strip_reasoning("<think>secret") == ""
    assert strip_reasoning("<think>one</think> middle <thinking>two</thinking>") == "middle"
    assert strip_reasoning("  plain text  ") == "plain text"
    assert strip_reasoning("<think></think>") == ""


def test_stream_filter_split_tag_and_outside_text():
    stream = ReasoningStreamFilter()
    assert stream.feed("hello <thi") == "hello "
    assert stream.feed("nk>secret") == ""
    assert stream.feed(" hidden</think> world") == " world"
    assert stream.flush() == ""


def test_stream_filter_unterminated_block_flushes_nothing_inside():
    stream = ReasoningStreamFilter()
    assert stream.feed("outside <thinking>hidden") == "outside "
    assert stream.flush() == ""


# -- review round (Antigravity, 2026-11-28) ----------------------------------------


def _stream(chunks):
    f = _Filter()
    return "".join(f.feed(c) for c in chunks) + f.flush()


def test_a_tag_that_only_starts_with_think_is_not_a_think_tag():
    assert _strip("<think-tank>keep me</think-tank>") == "<think-tank>keep me</think-tank>"
    assert _strip("a <thinker>b</thinker> c") == "a <thinker>b</thinker> c"
    assert _stream(["<think", "-tank>keep"]) == "<think-tank>keep"


def test_a_think_tag_with_attributes_is_removed():
    assert _strip('x<think id="1">secret</think>y') == "xy"
    assert _stream(["x<think ", 'id="1">sec', "ret</think>y"]) == "xy"


def test_nested_and_mismatched_think_tags_are_removed_whole():
    assert _strip("<think>a <think>b</think> c</think>done") == "done"
    assert _strip("<thinking>a <think>b</think> c</thinking>done") == "done"
    assert _stream(["<think>a <think>b</think> c</th", "ink>done"]) == "done"


def test_a_closing_tag_with_no_opener_is_plain_text():
    assert _strip("a</think>b") == "a</think>b"


def test_a_tag_split_at_every_byte_boundary_gives_the_same_text():
    text = "pre <think>hidden</think> mid <thinking x='1'>also</thinking> post <b>bold</b>"
    expected = _strip(text)
    for cut in range(1, len(text)):
        assert _stream([text[:cut], text[cut:]]) == expected


def test_a_trailing_less_than_sign_survives_the_end_of_the_stream():
    assert _stream(["x <"]) == "x <"
    assert _stream(["a < b and c"]) == "a < b and c"


def test_the_stream_filter_can_be_reused_after_flush():
    f = _Filter()
    f.feed("<think>unfinished")
    f.flush()
    assert f.feed("hi") + f.flush() == "hi"


def test_a_think_tag_inside_a_code_fence_is_kept():
    text = "see:\n```\n<think>x</think>\n```\ndone"
    assert _strip(text) == text
    assert _stream([text[:9], text[9:]]) == text


def test_an_unclosed_think_tag_inside_a_fence_does_not_delete_the_answer():
    text = "```\n<think>\n```\nthe real answer"
    assert _strip(text) == text


def test_a_megabyte_of_unterminated_openers_is_fast():
    start = time.perf_counter()
    assert _strip("<think>" * 150_000) == ""
    assert _strip("x" * 1_000_000) == "x" * 1_000_000
    assert time.perf_counter() - start < 3.0
