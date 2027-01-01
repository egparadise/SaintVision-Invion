"""The judgement of the last minute, on records like those of a browser."""
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import pytest

from card25_approval_clock import WARNING, problems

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
