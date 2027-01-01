"""The judgement of the last minute, on records like those of a browser."""
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import pytest

from card25_approval_clock import NOT_IN_ORDER, WARNING, problems

START = datetime(2027, 1, 1, tzinfo=timezone.utc)
DEADLINE = START + timedelta(seconds=90)


def screen(warn_from=60, shift=0, first=0.35, trip=20, late=None, stale=False, skip=()):
    """Answers every five seconds and a timer that follows the rule of the screen. Times in milliseconds."""
    answers = []
    for sent in range(0, 90_000, 5000):
        server = first * 1000 + sent + trip / 2
        if stale and sent == 0:
            server -= 1000  # the server renews its Date header only once a second
        answers.append(dict(sent=sent, answered=sent + trip, asksTime=sent == 0,
                            date=format_datetime(START + timedelta(milliseconds=server), usegmt=True)))
    offset, seen, last = None, [], None
    dates = {a["answered"]: (datetime.strptime(a["date"], "%a, %d %b %Y %H:%M:%S GMT").replace(tzinfo=timezone.utc)
                             - START).total_seconds() * 1000 for a in answers}
    for now in range(0, 90_000):
        if now in dates and (offset is None or offset + now < dates[now]):
            offset = dates[now] + 1000 - (now - trip)
        if offset is None:
            continue
        left = int((90_000 - offset - now) // 1000) + shift
        if left <= 0:
            seen.append(dict(at=now, text="만료됨 (00:00)", words=""))
            break
        row = (f"{left // 60:02d}:{left % 60:02d}", WARNING if left <= warn_from else "")
        if row != last and left not in skip:
            seen.append(dict(at=now + (late or 0), text=row[0], words=row[1]))
        last = row
    return seen, answers, DEADLINE


@pytest.mark.parametrize("case", [{}, {"first": 0.0}, {"first": 0.98}, {"trip": 400}, {"stale": True}])
def test_a_right_last_minute_has_no_problem(case):
    assert problems(*screen(**case)) == []


@pytest.mark.parametrize("case", [{"warn_from": 61}, {"warn_from": 59}, {"skip": (61,)}, {"skip": (60,)}, {"skip": (59,)},
                                  {"shift": 1}, {"shift": -1}, {"late": 1200}])
def test_a_wrong_or_missed_boundary_is_a_problem(case):
    assert problems(*screen(**case))


def test_without_the_servers_dates_nothing_is_accepted():
    seen, answers, deadline = screen()
    assert problems(seen, [], deadline) and problems([], answers, deadline)
    assert problems(seen, answers, deadline + timedelta(seconds=1))


@pytest.mark.parametrize("seconds, right", [((62, 61, 60, 59), True), ((61, 60, 59, 58), False)])
def test_a_date_just_behind_the_screens_time_does_not_move_it(seconds, right):
    """At 5005 ms the screen counts 6005 ms. A Date of 6000 ms is not later, however long the round trip was."""
    answers = [dict(sent=sent, answered=answered, asksTime=not sent,
                    date=format_datetime(START + timedelta(seconds=date), usegmt=True))
               for sent, answered, date in ((0, 10, 0), (4995, 5005, 6))]
    seen = [dict(at=26_001 + 1000 * i, text=f"{left // 60:02d}:{left % 60:02d}", words=WARNING if left <= 60 else "")
            for i, left in enumerate(seconds)]
    assert (problems(seen, answers, DEADLINE) == []) is right


def minute(rows, change=None, asks=False):
    """Rows of (milliseconds, seconds left, warning or not), and the server's answers.

    The first answer sets the clock so that 01:01 stands from 27001 and 01:00 from 28001. The change, sent at the
    first number with the Date of the second, puts it forward by 1000 * Date - sent.
    """
    sent = [(0, 0, True)] + ([(*change, asks)] if change else [])
    answers = [dict(sent=at, answered=at + 13 if at else 20, asksTime=own,
                    date=format_datetime(START + timedelta(seconds=date), usegmt=True)) for at, date, own in sent]
    return [dict(at=at, text=f"{left // 60:02d}:{left % 60:02d}", words=WARNING if warned else "")
            for at, left, warned in rows], answers, DEADLINE


@pytest.mark.parametrize("rows, change", [
    # Put forward by 1113 ms while 01:00 stood for its last 100 ms: 00:59 was never due. Seen in run 53152577063.
    ([(27_001, 61, 0), (28_001, 60, 1), (28_913, 58, 1), (29_888, 57, 1)], (28_887, 30)),
    # By 1600 ms, and drawn only when the screen looked again at the end of its second.
    ([(27_001, 61, 0), (28_001, 60, 1), (29_006, 58, 1), (29_401, 57, 1)], (28_400, 30)),
    # Over 01:00: the warning comes with the first digits after it.
    ([(27_001, 61, 0), (27_913, 59, 1), (28_901, 58, 1)], (27_900, 29)),
    # Over 01:01.
    ([(26_001, 62, 0), (26_913, 60, 1), (27_901, 59, 1)], (26_900, 28)),
])
def test_digits_the_clock_was_put_forward_over_are_not_missed(rows, change):
    assert problems(*minute(rows, change)) == []
    assert NOT_IN_ORDER in [one[0] for one in problems(*minute(rows))]  # the same rows without the change


@pytest.mark.parametrize("rows, change", [
    # No change: 00:59 was due for a whole second.
    ([(27_001, 61, 0), (28_001, 60, 1), (30_001, 58, 1)], None),
    # A Date that was not ahead, so the clock was not put forward.
    ([(27_001, 61, 0), (28_001, 60, 1), (30_001, 58, 1)], (28_700, 29)),
    # A change of 1900 ms, when 00:59 had been due for 112 ms already.
    ([(27_001, 61, 0), (28_001, 60, 1), (29_114, 57, 1)], (29_100, 31)),
    # The same when it had been due for 38 ms only: a late drawing is no reason.
    ([(27_005, 61, 0), (28_005, 60, 1), (29_045, 57, 1)], (29_025, 31)),
    # A change of 1113 ms explains 00:58 and not 00:57.
    ([(27_001, 61, 0), (28_001, 60, 1), (29_888, 57, 1)], (28_887, 30)),
    # A change of 1600 ms that came before the two rows.
    ([(25_401, 61, 0), (26_401, 60, 1), (28_401, 58, 1)], (20_400, 22)),
    # A change of 1113 ms that came after them.
    ([(27_001, 61, 0), (28_001, 60, 1), (30_001, 58, 1)], (30_887, 32)),
])
def test_missing_digits_without_a_change_of_that_size_are_a_problem(rows, change):
    """Every row is right by the clock of its moment, so only the order is at fault."""
    assert [one[0] for one in problems(*minute(rows, change))] == [NOT_IN_ORDER]


def test_digits_the_new_clock_still_had_to_show_are_missed():
    """Put forward at 27900 ms from 61.600 to 60.487 seconds: 01:00 and its warning were due for 487 ms."""
    seen, answers, deadline = minute([(27_505, 61, 0), (28_410, 59, 1)], (27_887, 29))
    assert [one[0] for one in problems(seen, answers, deadline + timedelta(milliseconds=500))] == [NOT_IN_ORDER]


def test_each_of_several_changes_is_judged_by_itself():
    """From 62.487 to 60.987 seconds and 100 ms later from 60.887 to 58.987: 01:00 was due between the two."""
    seen, answers, deadline = minute([(26_001, 62, 0), (26_614, 58, 1)], (26_500, 28))
    answers += minute([], (26_600, 30))[1][1:]
    assert [one[0] for one in problems(seen, answers, deadline)] == [NOT_IN_ORDER]


def test_digits_due_again_after_a_jump_are_missed():
    """Jumped over from 60.100 to 58.987 seconds, then put back by the screen's own question to 59.987."""
    seen, answers, deadline = minute([(27_001, 61, 0), (28_001, 60, 1), (29_951, 58, 1)], (28_887, 30))
    answers += minute([], (28_930, 29), asks=True)[1][1:]
    assert [one[0] for one in problems(seen, answers, deadline)] == [NOT_IN_ORDER]


@pytest.mark.parametrize("rows, change, asks", [
    ([(27_001, 61, 0), (28_001, 60, 1), (28_200, 61, 0), (28_400, 60, 1), (29_001, 59, 1)], None, False),
    # The screen asks for the time and is put back by 1900 ms: right by its clock, and still no last minute in order.
    ([(27_001, 61, 0), (28_001, 60, 1), (28_913, 61, 0), (28_950, 59, 1)], (28_900, 27), True),
])
def test_time_that_grows_is_a_problem(rows, change, asks):
    assert problems(*minute(rows, change, asks))


def test_a_change_of_the_clock_does_not_excuse_time_that_grows():
    rows = [(27_001, 61, 0), (28_001, 60, 1), (28_913, 61, 1), (28_950, 60, 1), (28_980, 59, 1)]
    assert NOT_IN_ORDER in [one[0] for one in problems(*minute(rows, (28_887, 30)))]


@pytest.mark.parametrize("rows", [
    [(27_001, 61, 1), (28_001, 60, 1), (28_913, 58, 1), (29_888, 57, 1)],  # early
    [(27_001, 61, 0), (28_001, 60, 0), (28_913, 58, 1), (29_888, 57, 1)],  # late
    [(27_001, 61, 0), (28_001, 60, 0), (28_300, 60, 1), (28_913, 58, 1)],  # late within the second
    [(27_001, 61, 0), (28_001, 60, 1), (28_913, 58, 0), (29_888, 57, 0)],  # gone again
    [(27_001, 61, 0), (28_001, 60, 0), (28_913, 58, 0), (29_888, 57, 0)],  # never
])
def test_a_change_of_the_clock_excuses_no_wrong_warning(rows):
    found = [one[0] for one in problems(*minute(rows, (28_887, 30)))]
    assert NOT_IN_ORDER in found and "the warning does not belong to the time shown" in found
