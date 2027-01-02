"""Stop intercepting a request of a browser test without losing another one."""

UNUSED = "**/never-requested-by-any-screen"


def stop_routing(page, pattern, handler=None):
    """Remove a route while interception stays on for this browser context.

    Removing the last route turns interception off in the browser. A request that the screen sends at
    that moment can then wait for ever: it never reaches the server and the screen gets no error.
    A route that matches nothing keeps interception on. It changes no request and no answer.
    """
    page.context.route(UNUSED, lambda route: route.continue_())
    page.unroute(pattern, handler)
