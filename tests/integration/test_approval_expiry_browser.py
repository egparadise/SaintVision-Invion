"""The 60-second expiry warning on the built screen: what Chromium really computes, and what a sleep changes."""
from datetime import datetime, timedelta, timezone
import re
import socket

from test_approval_browser import ROOT, pytestmark  # noqa: F401
from test_approvals import approval, request  # noqa: F401
from test_control_api import api  # noqa: F401
from test_server_container import business_login  # noqa: F401
from test_studio_browser import studio_business  # noqa: F401
from test_ui_gaps_browser import prod_bundle_page, running_business_server, synthetic_idp_for

NODES = re.compile(r'/v1/(projects/[^/]+/)?nodes(\?|$)')

CHECKING = '시간을 다시 확인하는 중'
BLOCKED = '서버에서 시간을 확인하지 못해 승인을 막아 두었습니다.'

# The PC's two clocks and its network, which the test can move or stop. The server and its answers stay real.
PC = """() => {
  const mono = performance.now.bind(performance), wall = Date.now, send = window.fetch;
  const pc = window.pc = { ahead: 0, stopped: null, silent: false, ticks: 0, later: window.setTimeout.bind(window) };
  let inside = false;
  // The countdown is the timer that sets itself again; the page also draws the time for other reasons.
  window.setTimeout = (run, ...rest) => {
    if (inside) pc.ticks += 1;
    return pc.later((...args) => { inside = true; try { run(...args); } finally { inside = false; } }, ...rest);
  };
  performance.now = () => pc.stopped ?? mono();
  // Ten minutes fast all the time: the page must not take over the PC's date.
  Date.now = () => wall() + 600000 + pc.ahead + (pc.stopped === null ? 0 : pc.stopped - mono());
  window.fetch = async (...request) => {
    if (pc.silent) return new Promise((_, stop) =>
      request[1]?.signal?.addEventListener('abort', () => stop(new DOMException('aborted', 'AbortError'))));
    const answer = await send(...request);
    if (pc.stopped === null || !answer.headers.has('date')) return answer;
    const headers = new Headers(answer.headers);  // A stopped clock must not be set right by the running server.
    headers.delete('date');
    return new Response(answer.body, { status: answer.status, headers });
  };
}"""

# Read the style in the same turn in which the digits change, so a slow test runner mixes nothing up.
WATCH = """() => {
  const box = document.querySelector('.approval-time-left');
  const timer = box.children[1];
  const state = window.expiry = { seen: [], started: [], ended: [], frames: [], timing: null };
  const read = () => {
    const style = getComputedStyle(timer), running = timer.getAnimations(), text = timer.textContent;
    const [m, s] = text.split(':').map(Number);
    if (running.length && !state.timing) {
      const { duration, iterations, endTime } = running[0].effect.getComputedTiming();
      state.timing = { duration, iterations, endTime };
    }
    state.seen.push({
      text, left: Number.isNaN(m * 60 + s) ? null : m * 60 + s, name: style.animationName, running: running.length,
      color: style.color, words: box.querySelector('[role=status]').textContent,
    });
  };
  timer.addEventListener('animationstart', (e) => {
    state.started.push(e.animationName);
    const step = () => {
      if (state.ended.length || state.frames.length > 5000) return;
      const style = getComputedStyle(timer);
      state.frames.push({ ring: style.boxShadow, color: style.color, opacity: style.opacity });
      requestAnimationFrame(step);
    };
    step();
  });
  timer.addEventListener('animationend', (e) => state.ended.push(e.elapsedTime));
  read();
  new MutationObserver(read).observe(timer, { characterData: true, childList: true, subtree: true });
}"""

# Every frame of a little more than two periods.
FRAMES = """() => new Promise((done) => {
  const timer = document.querySelector('.approval-time-left').children[1];
  const seen = [], start = document.timeline.currentTime;
  const step = () => {
    const style = getComputedStyle(timer);
    seen.push({ ring: style.boxShadow, color: style.color, opacity: style.opacity });
    if (document.timeline.currentTime - start < 2100) requestAnimationFrame(step); else done(seen);
  };
  requestAnimationFrame(step);
})"""

TIMING = """(selector) => {
  const { duration, iterations, endTime } =
    document.querySelector(selector).getAnimations()[0].effect.getComputedTiming();
  return { duration, iterations: Number.isFinite(iterations) ? iterations : 'forever', endTime };
}"""

COLOURS = """() => {
  const timer = document.querySelector('.approval-time-left').children[1];
  let back = timer;
  while (getComputedStyle(back).backgroundColor === 'rgba(0, 0, 0, 0)') back = back.parentElement;
  return [getComputedStyle(timer).color, getComputedStyle(back).backgroundColor,
    getComputedStyle(document.querySelector('.approval-time-left [role=status]')).color];
}"""


def contrast(first, second):
    def luminance(colour):
        red, green, blue = (
            c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
            for c in (int(v) / 255 for v in re.fullmatch(r'rgb\((\d+), (\d+), (\d+)\)', colour).groups())
        )
        return 0.2126 * red + 0.7152 * green + 0.0722 * blue

    dark, light = sorted((luminance(first), luminance(second)))
    return (light + 0.05) / (dark + 0.05)


def check_loading_placeholder(page):
    """The Node list placeholder moves, stops by itself while still loading, and obeys reduced motion."""
    from playwright.sync_api import expect

    held = []
    page.route(NODES, lambda route: held.append(route))  # Only delayed: the real server answers once released.
    page.goto(page.url)  # The token lives in memory, so this starts again at the sign-in.
    with page.expect_response(lambda r: r.url.endswith('/v1/projects')):
        page.get_by_role('button', name='조직 계정으로 로그인').click()
    page.get_by_test_id('header-tab-nodes').click()
    placeholder = page.locator('.skeleton')
    expect(placeholder).to_have_count(20)
    place = "getComputedStyle(document.querySelector('.skeleton')).backgroundPosition"
    count = "document.querySelector('.skeleton').getAnimations().length"
    assert page.evaluate(TIMING, '.skeleton') == {'duration': 1500, 'iterations': 3, 'endTime': 4500}
    first = page.evaluate(place)
    page.wait_for_function(f'{place} !== {first!r}')
    page.wait_for_function(f'{count} === 0', timeout=5_000)
    expect(placeholder).to_have_count(20)
    still = "getComputedStyle(document.querySelector('.skeleton')).animationName === 'none'"
    page.emulate_media(reduced_motion='reduce')
    page.wait_for_function(still)
    page.emulate_media(reduced_motion='no-preference')
    page.wait_for_function(f'{count} === 1')
    page.emulate_media(reduced_motion='reduce')
    page.wait_for_function(f'{still} && {count} === 0', timeout=1_000)
    assert held
    page.unroute(NODES)  # This also lets the held requests go on.
    expect(placeholder).to_have_count(0)


def last_row(page):
    return page.evaluate('window.expiry.seen.at(-1)')


def check_right_again(page, expires):
    """The digits are back and are the server's time, within the second or two that the header leaves open."""
    page.wait_for_function('window.expiry.seen.at(-1).left !== null', timeout=15_000)
    shown = page.evaluate("document.querySelector('.approval-time-left').children[1].textContent")
    real = (expires - datetime.now(timezone.utc)).total_seconds()
    minutes, seconds = shown.split(':')
    assert abs(int(minutes) * 60 + int(seconds) - real) <= 3, (shown, real)


def check_clock_in_doubt(page, expires):
    """A page that stood still, and a sleep that stopped the monotonic clock, while the server does not answer."""
    from playwright.sync_api import expect

    approve = page.get_by_role('button', name='승인 확정', exact=True)
    expect(approve).to_be_enabled()
    # The page's only thread is really held, so none of its timers can run.
    count = page.evaluate("""() => {
      const n = window.expiry.seen.length;
      for (const end = performance.now() + 8000; performance.now() < end;);
      return n;
    }""")
    page.wait_for_function('(n) => window.expiry.seen.length > n', arg=count)
    assert page.evaluate('(n) => window.expiry.seen[n].text', count) == CHECKING
    check_right_again(page, expires)

    votes = []
    page.on('request', lambda r: votes.append(r.url) if r.method == 'POST' and '/approvals/' in r.url else None)
    # In one turn: the PC sleeps for two minutes, loses the network, and somebody clicks before anything else runs.
    page.evaluate("""() => {
      window.pc.silent = true;
      window.pc.ahead += 120000;
      [...document.querySelectorAll('button')].find((b) => b.textContent.trim() === '승인 확정').click();
    }""")
    page.wait_for_function('(t) => window.expiry.seen.at(-1).text === t', arg=CHECKING)
    expect(approve).to_be_disabled()
    expect(page.get_by_role('button', name='반려', exact=True)).to_be_enabled()
    expect(page.get_by_test_id('approval-expiry-warning')).to_have_text(BLOCKED, timeout=20_000)
    expect(approve).to_be_disabled()
    assert last_row(page)['text'] == CHECKING and votes == []
    page.evaluate("""() => {
      window.pc.silent = false;
      [...document.querySelectorAll('button')].find((b) => b.textContent.trim() === '시간 다시 확인').click();
    }""")
    check_right_again(page, expires)
    expect(approve).to_be_enabled()
    assert votes == []


def stop_clocks(page):
    """Late in a second, so that the page's own timer, which waits for its end, comes back quickly."""
    page.evaluate("""() => new Promise((done) => {
      const timer = document.querySelector('.approval-time-left').children[1];
      const watch = new MutationObserver(() => {
        watch.disconnect();
        setTimeout(() => { window.pc.stopped = performance.now(); done(); }, 850);
      });
      watch.observe(timer, { characterData: true, childList: true, subtree: true });
    })""")


def step_to(page, left):
    """Moves both stopped clocks until exactly this many seconds are shown, however long the runner takes."""
    shown = page.evaluate("""async (left) => {
      const timer = document.querySelector('.approval-time-left').children[1];
      const read = () => { const [m, s] = timer.textContent.split(':').map(Number); return m * 60 + s; };
      while (read() > left) {
        if (timer.textContent.length !== 5) break;  // Not a time: the assertion below says what it is.
        const before = timer.textContent, { ticks } = window.pc;
        // Less than a timer may be late, or the page would rightly doubt its clock. So each step waits for the timer.
        window.pc.stopped += Math.min(2000, (read() - left) * 1000);
        while (timer.textContent === before || window.pc.ticks === ticks) await new Promise((next) => window.pc.later(next, 5));
      }
      return timer.textContent;
    }""", left)
    assert shown == f'{left // 60:02d}:{left % 60:02d}'


def open_approval(page, before_opening=lambda: None):
    from playwright.sync_api import expect

    with page.expect_response(lambda r: r.url.endswith('/v1/projects')):
        page.get_by_role('button', name='조직 계정으로 로그인').click()
    page.evaluate(PC)
    page.context.new_cdp_session(page).send('Emulation.setCPUThrottlingRate', {'rate': 6})
    page.get_by_test_id('header-tab-approvals').click()
    before_opening()
    expect(page.get_by_role('heading', name='승인할 작업 스냅샷')).to_be_visible(timeout=20_000)
    page.evaluate(WATCH)


def check_less_motion_during_the_flashes(page):
    """A new page: asking for less motion stops flashes that have begun, and taking it back starts none."""
    page.goto(page.url)  # The token lives in memory, so this starts again at the sign-in.
    open_approval(page)
    stop_clocks(page)
    step_to(page, 61)
    page.evaluate(WATCH)
    step_to(page, 60)
    page.wait_for_function('window.expiry.started.length > 0')
    page.emulate_media(reduced_motion='reduce')
    style = "getComputedStyle(document.querySelector('.approval-time-left').children[1])"
    page.wait_for_function(f'{style}.animationName === "none"')
    assert {f['ring'] for f in page.evaluate(FRAMES)} == {'none'}
    page.emulate_media(reduced_motion='no-preference')
    assert {f['ring'] for f in page.evaluate(FRAMES)} == {'none'}
    step_to(page, 59)
    last = last_row(page)
    assert (last['name'], last['running'], last['words']) == ('none', 0, '곧 만료됩니다')
    assert page.evaluate('window.expiry.started') == ['pulse']


def test_approval_expiry_warning_starts_at_60_seconds(studio_business, tmp_path):  # noqa: F811
    from playwright.sync_api import expect

    a = studio_business
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    origin = f'http://127.0.0.1:{port}'
    errors = []
    with running_business_server(a.e, tmp_path, a.jwt, allowed_origins=[origin]) as server, \
         synthetic_idp_for(a.jwt, origin, actor='alice') as (config, _seen), \
         prod_bundle_page(server.base_url, port, entry='/studio', config=config) as (page, _proxy):
        page.on('pageerror', lambda error: errors.append(str(error)))
        # Requested only once the page is ready, and the test never waits for this time to pass.
        expires = []

        def ask():
            expires.append(datetime.now(timezone.utc) + timedelta(seconds=300))
            a.policy['expiresAt'] = expires[0].isoformat()
            request(a)

        open_approval(page, ask)
        check_clock_in_doubt(page, expires[0])

        stop_clocks(page)
        step_to(page, 62)
        page.evaluate(WATCH)
        step_to(page, 61)
        page.evaluate(FRAMES)
        before = page.evaluate('window.expiry.seen')
        assert [row['left'] for row in before] == [62, 61]
        # An animation without its @keyframes has a computed name but never runs, so both are checked.
        assert all((r['name'], r['running'], r['words']) == ('none', 0, '') for r in before), before
        assert page.evaluate('window.expiry.started') == []

        step_to(page, 60)
        first = last_row(page)
        assert (first['left'], first['name'], first['running'], first['words']) == (60, 'pulse', 1, '곧 만료됩니다')
        page.wait_for_function('window.expiry.ended.length > 0', timeout=30_000)
        state = page.evaluate('window.expiry')
        assert state['timing'] == {'duration': 1000, 'iterations': 5, 'endTime': 5000}
        assert (state['started'], state['ended']) == (['pulse'], [5])
        assert len({f['ring'] for f in state['frames']}) > 2, 'Nothing visibly changes'
        assert {(f['color'], f['opacity']) for f in state['frames']} == {(first['color'], '1')}
        # The five flashes are over for good; the colour and the words stay.
        for left in (59, 55, 54):
            step_to(page, left)
        assert {f['ring'] for f in page.evaluate(FRAMES)} == {'none'}
        state = page.evaluate('window.expiry')
        after = [row for row in state['seen'] if row['left'] < 60]
        assert after and all((r['running'], r['words']) == (0, '곧 만료됩니다') for r in after), after
        assert state['started'] == ['pulse']
        assert {r['color'] for r in after} == {first['color']}
        assert first['color'] not in {r['color'] for r in before}

        for theme in ('light', 'dark'):
            page.evaluate("(t) => document.documentElement.setAttribute('data-theme', t)", theme)
            digits, back, words = page.evaluate(COLOURS)
            assert contrast(digits, back) >= 4.5 and contrast(words, back) >= 4.5, (theme, digits, back, words)

        # Changing the motion setting does not start the flashes of this approval again.
        page.emulate_media(reduced_motion='reduce')
        assert {f['ring'] for f in page.evaluate(FRAMES)} == {'none'}
        step_to(page, 53)
        assert contrast(page.evaluate(COLOURS)[0], back) >= 4.5
        page.locator('.approval-time-left').screenshot(path=str(ROOT / '.work/approval-expiry-reduced-motion.png'))
        page.emulate_media(reduced_motion='no-preference')
        assert {f['ring'] for f in page.evaluate(FRAMES)} == {'none'}
        step_to(page, 52)
        last = last_row(page)
        assert (last['name'], last['running'], last['words']) == ('none', 0, '곧 만료됩니다')
        assert page.evaluate('window.expiry.started') == ['pulse']
        check_less_motion_during_the_flashes(page)
        check_loading_placeholder(page)
    assert not errors
