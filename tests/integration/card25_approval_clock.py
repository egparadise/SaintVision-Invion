"""What the approval screen showed around the last minute, judged by the page's own records.

WATCH runs before the portal. It notes every change of the time left and of the warning, and every answer of the
server with its Date and when the request was sent and answered, all on the page's monotonic clock.
problems() works the time left out again from those Dates and the deadline, by the rule of the screen: the end of
the Date's second, counted from the sending, and put forward when a later Date is ahead. What it allows is only
what was observed: the round trip of the answer in use. The clock of the test runner plays no part.
Digits may be missing at the last minute only where the screen put its clock forward over them; see follows().
"""
from email.utils import parsedate_to_datetime
import re

WARNING = "곧 만료됩니다"
NOT_IN_ORDER = "01:01 without the warning, 01:00 and 00:59 with it were not seen one after another"
WATCH = """(() => {
  const state = window.approvalClock = { seen: [], answers: [] };
  const send = window.fetch;
  window.fetch = function (...args) {
    const sent = performance.now(), answer = send.apply(this, args);
    const url = new URL(args[0]?.url ?? args[0], location.href);
    if (url.origin === location.origin && url.pathname.startsWith('/v1/')) answer.then((r) => {
      if (r.ok) state.answers.push({ sent, answered: performance.now(), date: r.headers.get('date'),
        asksTime: args[1]?.cache === 'no-store' && url.search === '?limit=1' });
    }, () => {});
    return answer;
  };
  new MutationObserver(() => {
    const box = document.querySelector('.approval-time-left');
    if (!box) return;
    const row = { at: performance.now(), text: box.children[1].textContent,
      words: box.querySelector('[data-testid=approval-expiry-warning]').textContent };
    const last = state.seen[state.seen.length - 1];
    if (!last || last.text !== row.text || last.words !== row.words) state.seen.push(row);
  }).observe(document, { subtree: true, childList: true, characterData: true });
})();"""


def seconds(text):
    """The digits of a running timer, or None when it shows no time or has ended."""
    digits = re.fullmatch(r"(\d\d):(\d\d)", text)
    return int(digits[1]) * 60 + int(digits[2]) if digits else None


def clock_changes(answers):
    """[when, offset to the server's time, round trip] of each answer the screen counted from, in order.

    The screen's rule: the answer to its own question for the time, then only a Date later than its own time.
    Should a Date be so close to it that the screen decided otherwise, the time shown differs and the test fails.
    """
    changes = []
    for answer in sorted((a for a in answers if a["date"]), key=lambda a: a["answered"]):
        date, at = parsedate_to_datetime(answer["date"]).timestamp() * 1000, answer["answered"]
        if answer["asksTime"] or changes and changes[-1][1] + at < date:
            changes.append([at, date + 1000 - answer["sent"], at - answer["sent"]])
    return changes


def follows(one, other, changes, deadline):
    """Whether the second row is the next one the screen had to show.

    It is the next second, or every digit between was jumped over: it lies strictly between the digits just before
    and just after one change of the clock, and no clock in use between the two rows counted through it. A digit
    that was due even for a millisecond is missing. Nothing is allowed for drawing.
    """
    (left, _, at), (then, _, drawn) = one, other
    if left is None or then is None or then >= left:
        return False
    clocks = [change for change in changes if change[0] <= at][-1:]
    clocks += [change for change in changes if at < change[0] <= drawn]
    starts = [at] + [change[0] for change in clocks[1:]]
    # The digits each clock started and ended with.
    counted = [[int((deadline - clock[1] - moment) // 1000) for moment in (start, end)]
               for clock, start, end in zip(clocks, starts, starts[1:] + [drawn])]
    return all(any(before[1] > digits > after[0] for before, after in zip(counted, counted[1:]))
               and not any(first >= digits >= last for first, last in counted) for digits in range(then + 1, left))


def crosses_the_minute(rows, changes, deadline):
    """Whether 01:01 without the warning, then 01:00 and 00:59 with it, came one after another from the first row."""
    if len(rows) < 2 or None in (rows[0][0], rows[1][0]) or not rows[0][0] >= 61 > rows[1][0] or rows[0][1]:
        return False
    for one, other in zip(rows, rows[1:]):
        if not follows(one, other, changes, deadline) or other[1] != WARNING:
            return False
        if other[0] <= 59:
            return True
    return False


def problems(seen, answers, expires):
    """What is wrong with the last minute on the screen; nothing when the list is empty."""
    wrong, deadline = [], expires.timestamp() * 1000
    rows = [(seconds(row["text"]), row["words"], row["at"]) for row in seen]
    running = [row for row in rows if row[0] is not None]
    if not any(crosses_the_minute(rows[i:], clock_changes(answers), deadline) for i in range(len(rows))):
        wrong.append([NOT_IN_ORDER, [[left, words] for left, words, _ in rows if left is None or 57 <= left <= 63]])
    wrong += [["the warning does not belong to the time shown", left, words] for left, words, _ in running
              if words != (WARNING if left <= 60 else "")]
    changes, clock, before = clock_changes(answers), None, None
    for left, _, at in running:
        while changes and changes[0][0] <= at:
            clock = changes.pop(0)
        # Just after a change to the next second a whole second is left, so less than the digits say is an error.
        ticked, before = before == left + 1, left
        if clock is None:
            wrong.append(["a time was shown before the server had told its own", left])
            continue
        rest, trip = deadline - clock[1] - at, clock[2]
        if not left * 1000 - (0 if ticked else trip) <= rest <= left * 1000 + 1000 + trip:
            wrong.append(["the time shown differs from the deadline and the server's Date", left, round(rest), round(trip)])
    return wrong
