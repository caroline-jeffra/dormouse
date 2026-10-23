import io

from dormouse.progress import DotProgress, NoProgress, Progress


def test_a_stage_prints_its_label_then_a_dot_per_item_then_done() -> None:
    out = io.StringIO()
    progress = DotProgress(out)
    progress.stage("scanning 3 repos", total=3)
    progress.advance()
    progress.advance()
    progress.advance()
    progress.done()
    assert out.getvalue() == "scanning 3 repos ... done\n"


def test_dots_are_scaled_down_for_long_stages() -> None:
    out = io.StringIO()
    progress = DotProgress(out, width=10)
    progress.stage("looking up 1000 packages", total=1000)
    for _ in range(1000):
        progress.advance()
    progress.done()
    assert out.getvalue() == "looking up 1000 packages .......... done\n"


def test_a_stage_without_items_shows_three_dots() -> None:
    out = io.StringIO()
    progress = DotProgress(out)
    progress.stage("publishing")
    progress.done()
    assert out.getvalue() == "publishing ... done\n"


def test_a_new_stage_or_close_ends_an_unfinished_line() -> None:
    out = io.StringIO()
    progress = DotProgress(out)
    progress.stage("first", total=2)
    progress.advance()
    progress.stage("second")
    progress.close()
    progress.close()
    assert out.getvalue() == "first .\nsecond\n"


def test_advancing_past_the_total_adds_no_dots() -> None:
    out = io.StringIO()
    progress = DotProgress(out)
    progress.stage("x", total=1)
    progress.advance()
    progress.advance()
    progress.done()
    assert out.getvalue() == "x . done\n"


def test_no_progress_is_a_progress() -> None:
    progress: Progress = NoProgress()
    progress.stage("anything", total=5)
    progress.advance()
    progress.done()
