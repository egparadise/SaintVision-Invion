"""The 60-second expiry warning on the built screen: what Chromium really computes, on the real clock."""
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

# Read the style in the same turn in which the digits change, so no second is missed or mixed up.
WATCH = """() => {
  const box = document.querySelector('.approval-time-left');
  const timer = box.children[1];
  const read = () => {
    const style = getComputedStyle(timer);
    const [m, s] = timer.textContent.split(':').map(Number);
    window.expirySeen.push({
      left: m * 60 + s, name: style.animationName, running: timer.getAnimations().length,
      color: style.color, words: box.querySelector('[role=status]').textContent,
    });
  };
  window.expirySeen = [];
  read();
  new MutationObserver(read).observe(timer, { characterData: true, childList: true, subtree: true });
}"""

# Every frame of a little more than two periods.
FRAMES = """() => new Promise((done) => {
  const timer = document.querySelector('.approval-time-left').children[1];
  const seen = [], start = performance.now();
  const step = (now) => {
    const style = getComputedStyle(timer);
    seen.push({ ring: style.boxShadow, color: style.color, opacity: style.opacity });
    if (now - start < 2100) requestAnimationFrame(step); else done(seen);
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


def check_time_after_stopped_timers(page, expires):
    """The page's only thread is really held for eight seconds, so none of its timers can run."""
    last, count = page.evaluate("""() => {
      const seen = [window.expirySeen.at(-1).left, window.expirySeen.length];
      for (const end = performance.now() + 8000; performance.now() < end;);
      return seen;
    }""")
    page.wait_for_function('(n) => window.expirySeen.length > n', arg=count, timeout=1_000)
    shown = page.evaluate('window.expirySeen.at(-1).left')
    real = (expires - datetime.now(timezone.utc)).total_seconds()
    assert page.evaluate('(n) => window.expirySeen[n].left', count) <= last - 8, 'It went on from where it stood'
    assert abs(shown - real) <= 3, (shown, real)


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
        a.policy['expiresAt'] = (datetime.now(timezone.utc) + timedelta(seconds=100)).isoformat()
        request(a)
        with page.expect_response(lambda r: r.url.endswith('/v1/projects')):
            page.get_by_role('button', name='조직 계정으로 로그인').click()
        # A wrong PC clock must not matter: ten minutes fast, and this approval would long be over.
        page.evaluate('() => { const now = Date.now; Date.now = () => now() + 600000 }')
        page.get_by_test_id('header-tab-approvals').click()
        expect(page.get_by_role('heading', name='승인할 작업 스냅샷')).to_be_visible()
        page.evaluate(WATCH)
        assert page.evaluate('window.expirySeen[0].left') > 61, 'The page opened too late to see 61 seconds'

        page.wait_for_function('window.expirySeen.at(-1).left <= 60', timeout=60_000)
        timing = page.evaluate(TIMING, '.approval-time-left > span:nth-child(2)')
        assert timing == {'duration': 1000, 'iterations': 5, 'endTime': 5000}
        frames = page.evaluate(FRAMES)
        assert len({f['ring'] for f in frames}) > 2, 'Nothing visibly changes'
        assert len({(f['color'], f['opacity']) for f in frames}) == 1 and frames[0]['opacity'] == '1'

        page.wait_for_function('window.expirySeen.at(-1).left <= 53', timeout=20_000)
        seen = page.evaluate('window.expirySeen')
        assert set(range(53, 62)) <= {row['left'] for row in seen}, seen
        before = [row for row in seen if row['left'] > 60]
        after = [row for row in seen if row['left'] <= 60]
        # An animation without its @keyframes has a computed name but never runs, so both are checked.
        assert all((r['name'], r['running'], r['words']) == ('none', 0, '') for r in before), before
        assert all((r['name'], r['words']) == ('pulse', '곧 만료됩니다') for r in after), after
        # Five flashes end as 55 appears, so that second may show either; the colour and words stay.
        assert all(r['running'] == 1 for r in after if r['left'] > 55), after
        assert all(r['running'] == 0 for r in after if r['left'] < 55), after
        assert {f['ring'] for f in page.evaluate(FRAMES)} == {'none'}
        assert len({r['color'] for r in after}) == 1
        assert not {r['color'] for r in before} & {r['color'] for r in after}

        for theme in ('light', 'dark'):
            page.evaluate("(t) => document.documentElement.setAttribute('data-theme', t)", theme)
            digits, back, words = page.evaluate(COLOURS)
            assert contrast(digits, back) >= 4.5 and contrast(words, back) >= 4.5, (theme, digits, back, words)

        # Asking for less motion also stops flashes that have already begun.
        style = "getComputedStyle(document.querySelector('.approval-time-left').children[1])"
        running = "document.querySelector('.approval-time-left').children[1].getAnimations().length === 1"
        page.emulate_media(reduced_motion='reduce')
        page.wait_for_function(f'{style}.animationName === "none"')
        page.emulate_media(reduced_motion='no-preference')
        page.wait_for_function(running)
        page.emulate_media(reduced_motion='reduce')
        still = page.evaluate(FRAMES)
        assert {f['ring'] for f in still} == {'none'}
        last = page.evaluate('window.expirySeen.at(-1)')
        assert 0 < last['left'] < 60
        assert (last['name'], last['running'], last['words']) == ('none', 0, '곧 만료됩니다')
        assert contrast(page.evaluate(COLOURS)[0], back) >= 4.5
        page.locator('.approval-time-left').screenshot(path=str(ROOT / '.work/approval-expiry-reduced-motion.png'))
        page.emulate_media(reduced_motion='no-preference')
        check_time_after_stopped_timers(page, datetime.fromisoformat(a.policy['expiresAt']))
        check_loading_placeholder(page)
    assert not errors
