"""One observation turn of a screen journey's own worker."""

from time import sleep

from inv.errors import DomainError


def poll_resources(observer, node, report):
    """Ask again when a request of the product observed the same Node meanwhile.

    Starting or resuming a Run observes the Node too. When that observation overlaps this one, the kernel
    refuses the older of the two (409), or the Node is still busy with the other (503). Neither says anything
    is wrong, so ask again with the same waits as RestrictedWorkspaceRuntime.observe. Any other error, and the
    same refusal once those waits are used up, is raised. The report counts how often it asked again
    and how often that was not enough.
    """
    busy, superseded = iter((0.05, 0.10, 0.20, 0.40)), iter((0.01, 0.02))
    while True:
        try:
            return observer.poll_resources(node)
        except DomainError as error:
            if error.code != "NODE-0050" or not error.retryable or error.status not in (409, 503):
                raise
            counts = report["observationsAskedAgain"]
            wait = next(busy if error.status == 503 else superseded, None)
            if wait is None:
                counts["exhausted"] += 1
                raise
            counts[str(error.status)] += 1
            sleep(wait)
