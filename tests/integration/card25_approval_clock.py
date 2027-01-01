"""What the approval screen showed around the last minute, judged by the page's own records.

WATCH runs before the portal. It notes every change of the time left and of the warning, and every answer of the
server with its Date and when the request was sent and answered, all on the page's monotonic clock.
problems() works the time left out again from those Dates and the deadline, by the rule of the screen: the end of
the Date's second, counted from the sending, and put forward when a later Date is ahead. What it allows is only
what was observed: the round trip of the answer in use. The clock of the test runner plays no part.
"""
from email.utils import parsedate_to_datetime
import re

WARNING = "곧 만료됩니다"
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


def possible_clocks(answers, at):
    """The answers the screen may be counting from at this moment. More than one only when a Date was so close to
    the screen's own time that the observed round trip cannot tell whether the screen went on to it."""
    clocks = []
    for answer in sorted(answers, key=lambda a: a["answered"]):
        if answer["answered"] > at or not answer["date"]:
            continue
        date = parsedate_to_datetime(answer["date"]).timestamp() * 1000
        trip = answer["answered"] - answer["sent"]
        new = (date + 1000 - answer["sent"], trip)
        if answer["asksTime"]:
            clocks = [new]
            continue
        following = []
        for clock in clocks:
            behind = date - (clock[0] + answer["answered"])
            following += [clock] if behind <= trip else []
            following += [new] if behind > -trip else []
        clocks = list(dict.fromkeys(following))
    return clocks


def problems(seen, answers, expires):
    """What is wrong with the last minute on the screen; nothing when the list is empty."""
    wrong, deadline = [], expires.timestamp() * 1000
    rows = [(seconds(row["text"]), row["words"], row["at"]) for row in seen]
    running = [row for row in rows if row[0] is not None]
    shown = [(left, words) for left, words, _ in rows]
    boundary = [(61, ""), (60, WARNING), (59, WARNING)]
    if not any(shown[i:i + 3] == boundary for i in range(len(shown))):
        wrong.append(["01:01 without the warning, 01:00 and 00:59 with it were not seen one after another",
                      [row for row in shown if row[0] is None or 57 <= row[0] <= 63]])
    wrong += [["the warning does not belong to the time shown", left, words] for left, words, _ in running
              if words != (WARNING if left <= 60 else "")]
    before = None
    for left, _, at in running:
        # Just after a change to the next second a whole second is left, so less than the digits say is an error.
        ticked, before = before == left + 1, left
        clocks = possible_clocks(answers, at)
        again = [(deadline - offset - at, trip) for offset, trip in clocks]
        if not any(left * 1000 - (0 if ticked else trip) <= rest <= left * 1000 + 1000 + trip for rest, trip in again):
            wrong.append(["the time shown differs from the deadline and the server's Date", left,
                          [[round(rest), round(trip)] for rest, trip in again]])
    return wrong
