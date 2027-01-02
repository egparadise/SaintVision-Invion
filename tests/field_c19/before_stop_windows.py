"""NB-276b pasted into a real Windows PowerShell 5.1 window."""
import os
import subprocess
import time

from boot_windows import paste
from keys_windows import TRUST, own_files


def ps(text):
    return subprocess.run(["powershell.exe", "-NoProfile", "-Command", text], capture_output=True, text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)


def main():
    own_files()
    os.environ.pop("PSModulePath", None)

    def no(label, said):
        out = paste("NB-276b", {})[1]
        assert said in out.replace("\r\n", "") and "BEFORE_STOP_OK PC5 2" not in out, (label, out[-1200:])
        print("REFUSED NB-276b", label, flush=True)
    ps("Stop-Service W32Time -Force")
    no("the time service stopped", "Windows Time")
    # The runner is a virtual machine whose host gives the time and whose service stays in "Hold".
    # The block wants "Sync", so this machine asks a time server as a real PC does. The block is not changed.
    base = "HKLM:\\SYSTEM\\CurrentControlSet\\Services\\W32Time\\"
    ps(f"Set-ItemProperty '{base}TimeProviders\\VMICTimeProvider' Enabled 0; Set-ItemProperty '{base}TimeProviders\\NtpClient' SpecialPollInterval 16; "
       f"Set-ItemProperty '{base}Config' HoldPeriod 1; Set-Service W32Time -StartupType Manual; Start-Service W32Time; "
       "w32tm /config /manualpeerlist:'time.windows.com,0x9' /syncfromflags:manual /update; Restart-Service W32Time")
    TRUST.mkdir(exist_ok=True)
    for _ in range(40):
        ps("w32tm /resync /force")
        out = paste("NB-276b", {})[1]
        if "BEFORE_STOP_OK PC5 2" in out:
            break
        print("STATE", [x for x in ps("w32tm /query /status /verbose").stdout.splitlines() if x.startswith(("State", "Source:", "Last Sync"))], flush=True)
        time.sleep(6)
    else:
        raise AssertionError((out[-1200:], ps("w32tm /query /status /verbose").stdout))
    print("OK NB-276b", flush=True)
    TRUST.rmdir()
    no("no key folder", "PC5의 키 폴더가 없습니다")
    TRUST.mkdir()
    ps("w32tm /config /syncfromflags:no /update; Set-ItemProperty HKLM:\\SYSTEM\\CurrentControlSet\\Services\\W32Time\\Parameters Type NoSync")
    no("automatic time switched off", "자동 시각 맞춤 꺼짐")
    print("before_stop windows PASS", flush=True)


main()
