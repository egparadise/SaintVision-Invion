"""End-to-end cases selected only by the hosted release workflow."""
import os
import subprocess


def test_pc3_first_job():
    subprocess.run(["bash", "tests/release_journey.sh"], check=True)


def test_pc3_start_order():
    subprocess.run(["bash", "tests/release_journey.sh", "start-order"], check=True)


def test_pc3_gateway_systemd():
    subprocess.run(["bash", "tests/pc3_gateway_systemd.sh"], check=True)


def test_pc3_data_recovery():
    subprocess.run(["bash", "tests/release_only_pc3.sh"], check=True)


def test_failed_upgrade(record_testsuite_property):
    record_testsuite_property("retry", os.environ["REHEARSE_RETRY"])
    subprocess.run(["bash", "tests/release_journey.sh", "failed-upgrade"], check=True)
