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
        page.get_by_test_id('header-tab-approvals').click()
        expect(page.get_by_role('heading', name='승인할 작업 스냅샷')).to_be_visible()
        page.evaluate(WATCH)
        assert page.evaluate('window.expirySeen[0].left') > 61, 'The page opened too late to see 61 seconds'

        page.wait_for_function('window.expirySeen.at(-1).left <= 58', timeout=60_000)
        seen = page.evaluate('window.expirySeen')
        assert {61, 60, 59} <= {row['left'] for row in seen}, seen
        before = [row for row in seen if row['left'] > 60]
        after = [row for row in seen if row['left'] <= 60]
        # An animation without its @keyframes has a computed name but never runs, so both are checked.
        assert all((r['name'], r['running'], r['words']) == ('none', 0, '') for r in before), before
        assert all((r['name'], r['running'], r['words']) == ('pulse', 1, '곧 만료됩니다') for r in after), after
        assert not {r['color'] for r in before} & {r['color'] for r in after}

        timing = page.evaluate("""() => {
          const effect = document.querySelector('.approval-time-left').children[1].getAnimations()[0].effect;
          return { ...effect.getComputedTiming(), iterations: String(effect.getComputedTiming().iterations) };
        }""")
        assert timing['duration'] == 1000 and timing['iterations'] == 'Infinity'
        frames = page.evaluate(FRAMES)
        assert len({f['ring'] for f in frames}) > 2, 'Nothing visibly changes'
        assert len({(f['color'], f['opacity']) for f in frames}) == 1 and frames[0]['opacity'] == '1'

        for theme in ('light', 'dark'):
            page.evaluate("(t) => document.documentElement.setAttribute('data-theme', t)", theme)
            digits, back, words = page.evaluate(COLOURS)
            assert contrast(digits, back) >= 4.5 and contrast(words, back) >= 4.5, (theme, digits, back, words)

        page.emulate_media(reduced_motion='reduce')
        still = page.evaluate(FRAMES)
        assert {f['ring'] for f in still} == {'none'}
        last = page.evaluate('window.expirySeen.at(-1)')
        assert 0 < last['left'] < 60
        assert (last['name'], last['running'], last['words']) == ('none', 0, '곧 만료됩니다')
        assert contrast(page.evaluate(COLOURS)[0], back) >= 4.5
        page.locator('.approval-time-left').screenshot(path=str(ROOT / '.work/approval-expiry-reduced-motion.png'))
        page.emulate_media(reduced_motion='no-preference')
        page.wait_for_function("document.querySelector('.approval-time-left').children[1].getAnimations().length === 1")
    assert not errors
