from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from lan_pki import ca_pair, issue


@pytest.mark.parametrize("duration", [None, timedelta(days=6), timedelta(minutes=1)])
def test_leaf_validity_includes_clock_skew(duration):
    key, ca = ca_pair()
    now = datetime.now(timezone.utc).replace(microsecond=0)
    leaf = issue(key, ca, key.public_key(), "urn:example:peer", now=now, valid_for=duration)
    assert leaf.not_valid_before_utc == now - timedelta(minutes=5)
    assert now < leaf.not_valid_after_utc <= ca.not_valid_after_utc
    assert leaf.not_valid_after_utc - leaf.not_valid_before_utc <= timedelta(days=6)
    if duration == timedelta(minutes=1):
        assert leaf.not_valid_after_utc == now + duration


@pytest.mark.parametrize("duration", [timedelta(), timedelta(days=6, seconds=1)])
def test_out_of_range_is_refused(duration):
    key, ca = ca_pair()
    with pytest.raises(ValueError):
        issue(key, ca, key.public_key(), "urn:example:peer", valid_for=duration)
