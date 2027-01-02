"""The one operator's emergency stop while the last sample keeps the control row, on the real screen.

Chromium, the configured server and PostgreSQL. No answer is made up: a route only takes the row
lock before the browser's own request goes on, or drops an answer the server really gave.
"""
from contextlib import contextmanager
import time
from uuid import uuid4

import psycopg
import pytest

from single_operator_db import enable_single
from test_admin_containment_browser import ROOT, portal, pytestmark, row, studio_business, synthetic_idp  # noqa: F401
from test_admin_containment_browser import api, approval, business_login  # noqa: F401

SWITCH = 'SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id=%s'
USED = "SELECT count(*) FILTER (WHERE status='consumed'), count(*) FROM inv.containment_approvals WHERE tenant_id=%s"


class Row:
    """The lock a sample holds on the control row, held until it is let go."""
    def __init__(self, a):
        self.a, self.conn = a, None

    def take(self):
        if self.conn is None:
            self.conn = psycopg.connect(self.a.e.owner)
            self.conn.execute('SELECT 1 FROM inv.tenant_controls WHERE tenant_id=%s FOR SHARE', (self.a.e.tenant,))

    def free(self):
        if self.conn is not None:
            self.conn.rollback()
            self.conn.close()
            self.conn = None


@contextmanager
def screen(a, tmp_path):
    from playwright.sync_api import expect
    with psycopg.connect(a.e.owner) as conn:
        enable_single(conn, a.e.tenant, a.jwt.subject('requester'), uuid4())
    held = Row(a)
    with portal(a, tmp_path, provisioned=True) as sign_in:
        page = sign_in('requester')
        expect(page.get_by_test_id('containment-single-mode')).to_be_visible(timeout=15_000)
        page.get_by_test_id('containment-operation').select_option('kill')
        answers = []
        page.on('response', lambda r: answers.append((r.url.rsplit('/v1/', 1)[1], r.status))
                if r.request.method == 'POST' and '/v1/' in r.url else None)
        try:
            yield page, held, answers, expect
        finally:
            held.free()


def stopped(a):
    return row(a, SWITCH, a.e.tenant)[0]


def failed(page, expect):
    box = page.get_by_test_id('containment-stop-failed')
    expect(box).to_be_visible(timeout=20_000)
    button = page.get_by_test_id('containment-stop-retry')
    expect(button).to_be_enabled(timeout=20_000)
    return box.inner_text(), button


def blocked(a, page, expect, what):
    expect(page.get_by_test_id('kill-switch-active-banner')).to_be_visible(timeout=20_000)
    expect(page.get_by_test_id('containment-stop-failed')).to_have_count(0)
    # The answer alone is not enough: the target itself has been read again when this text goes away.
    expect(page.get_by_test_id('containment-status')).not_to_contain_text('확인하지 못했습니다', timeout=20_000)
    text = page.get_by_test_id('containment-status').inner_text()
    used, made = row(a, USED, a.e.tenant)
    print(f'SCREEN {what} blocked: {text} | requests made={made} used={used}')
    assert stopped(a) is True and used == 1
    page.screenshot(path=str(ROOT / f'.work/stop-screen-{what}-blocked.png'), full_page=True)


@pytest.mark.parametrize('when', ['from-the-start', 'at-the-stop'])
def test_refused_stop_is_pressed_again(studio_business, tmp_path, when):  # noqa: F811
    a = studio_business
    with screen(a, tmp_path) as (page, held, answers, expect):
        if when == 'from-the-start':
            held.take()
        else:
            # The same address is also read with GET; only the stop itself meets the lock.
            page.route('**/kill-switch', lambda route: (held.take() if route.request.method == 'POST' else None, route.continue_()))
        page.get_by_test_id('containment-propose').click()
        for turn in (1, 2):
            text, button = failed(page, expect)
            print(f'SCREEN {when} refused {turn}: {text!r} | {answers[-1]}')
            at = answers[-1][0].split('?')[0]
            assert at == ('operations/kill-switch' if when == 'at-the-stop' else at), answers
            assert 'RES-0007' in text and answers[-1][1] == 503 and stopped(a) is False
            expect(page.get_by_test_id('kill-switch-active-banner')).to_have_count(0)
            page.screenshot(path=str(ROOT / f'.work/stop-screen-{when}-refused-{turn}.png'), full_page=True)
            if turn == 1:
                seen = len(answers)
                button.click()
                page.wait_for_function('() => !document.querySelector("[data-testid=containment-stop-retry]")'
                                       ' || document.querySelector("[data-testid=containment-stop-retry]").disabled')
                deadline = time.monotonic() + 20
                while len(answers) == seen and time.monotonic() < deadline:
                    page.wait_for_timeout(50)
                assert len(answers) > seen
        page.unroute('**/kill-switch')
        held.free()
        begin = time.monotonic()
        page.get_by_test_id('containment-stop-retry').click()
        blocked(a, page, expect, when)
        print(f'SCREEN {when} from the press to the shown block: {time.monotonic() - begin:.2f} s')


def test_lost_answer_is_looked_up_by_the_same_button(studio_business, tmp_path):  # noqa: F811
    a = studio_business
    with screen(a, tmp_path) as (page, _held, _answers, expect):
        def lose(route):
            if route.request.method != 'POST':
                return route.continue_()
            assert route.fetch().ok         # 200 with no work to cancel, 202 with some
            route.abort()
        page.route('**/kill-switch', lose)
        page.get_by_test_id('containment-propose').click()
        text, button = failed(page, expect)
        print(f'SCREEN lost: {text!r}')
        assert '확인하지 못했습니다' in text and stopped(a) is True
        page.unroute('**/kill-switch')
        button.click()
        blocked(a, page, expect, 'lost')
