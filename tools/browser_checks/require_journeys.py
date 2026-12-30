"""Fail unless a JUnit report holds exactly the named tests and every one of them passed."""
import sys
import xml.etree.ElementTree as ET


def problems(path, expected):
    cases = ET.parse(path).findall('.//testcase')
    names = [case.get('name') for case in cases]
    found = [f'{case.get("name")}: {tag}' for case in cases for tag in ('failure', 'error', 'skipped')
             if case.find(tag) is not None]
    if not expected or sorted(names) != sorted(expected):
        found.append(f'expected {sorted(expected)}, ran {sorted(names)}')
    return found


if __name__ == '__main__':
    found = problems(sys.argv[1], sys.argv[2:])
    print('\n'.join(found) or f'{len(sys.argv) - 2} journeys passed, 0 skipped')
    sys.exit(bool(found))
