"""Runs the two blocks as they are. usage: t.py linux|windows"""
import re,subprocess,sys,os,pathlib
t=pathlib.Path('pre-install.md').read_text('utf8'); bad=0
def check(n,c,o=''):
    global bad
    print('ok  ' if c else 'FAIL',n, '' if c else o[-900:]); bad+=not c
if sys.argv[1]=='linux':
    b=re.search(r'NB-222a.*?```bash\n(.*?)```',t,re.S)[1]
    t0="filled(){ :; }\nstart() { set -euo pipefail; exec </dev/null; trap 'echo \"종료 코드 $?\"' EXIT; }\n"
    def sh(x): return subprocess.run(['bash','-c',x],capture_output=True,text=True)
    def go(h='4',pre=''):
        p=subprocess.run(['bash'],input=t0+pre+'\n'+b.replace('<4 또는 6>',h),capture_output=True,text=True,timeout=60); return p.stdout+p.stderr
    print(go()); check('blank',' root 셸에서 HOURS' in go('9'))
    for x in ('systemctl stop apt-daily.timer apt-daily-upgrade.timer','systemctl mask sleep.target suspend.target hibernate.target','shutdown -c'): print(sh(x).stderr)
    clean=go(); print('CLEAN',clean); check('calm machine passes','INSTALL_WINDOW_OK' in clean and '종료 코드 0' in clean,clean)
    before=sh('systemctl list-timers --all --no-pager | wc -l; sha256sum /etc/systemd/logind.conf /etc/crontab').stdout
    cases=[('shutdown -r +200','shutdown -c','예약된 종료'),
     ('printf "0 3 * * * root /sbin/reboot\\n" > /etc/cron.d/zz','rm /etc/cron.d/zz','예약 작업에 종료'),
     ('cp /bin/bash /tmp/dpkg; rm -f /tmp/ff; mkfifo /tmp/ff; setsid /tmp/dpkg -c "exec 3<>/tmp/ff; read -t 60 -u3; true" >/dev/null 2>&1 & sleep 1','pkill -x dpkg','업데이트가 돌고'),
     ('mkdir -p /etc/systemd/logind.conf.d; printf "[Login]\\nIdleAction=suspend\\n" > /etc/systemd/logind.conf.d/zz.conf; systemctl kill -s HUP systemd-logind; sleep 1','rm /etc/systemd/logind.conf.d/zz.conf; systemctl kill -s HUP systemd-logind; sleep 1','오래 쓰지'),
     ('mkdir -p /run/systemd/system/apt-daily-upgrade.timer.d; printf "[Timer]\\nOnCalendar=\\nOnCalendar=hourly\\nRandomizedDelaySec=0\\n" > /run/systemd/system/apt-daily-upgrade.timer.d/z.conf; systemctl daemon-reload; systemctl start apt-daily-upgrade.timer','systemctl stop apt-daily-upgrade.timer; rm -r /run/systemd/system/apt-daily-upgrade.timer.d; systemctl daemon-reload','자동 업데이트(apt-daily-upgrade.timer)'),
     ('printf "Unattended-Upgrade::Automatic-Reboot \\"true\\";\\n" > /etc/apt/apt.conf.d/99z; touch /run/reboot-required','rm /etc/apt/apt.conf.d/99z','자동 재시작이')]
    for on,off,text in cases:
        sh('for i in $(seq 90); do pgrep -x "apt|apt-get|dpkg|unattended-upgr" >/dev/null || break; sleep 1; done')    # a restarted timer may run a missed update
        sh(on); o=go(); check(text,text in o and 'INSTALL_NOT_SAFE 1' in o and '종료 코드 3' in o,o); sh(off)
    sh('for i in $(seq 90); do pgrep -x "apt|apt-get|dpkg|unattended-upgr" >/dev/null || break; sleep 1; done')
    sh('printf "@reboot root true\\n# reboot\\n" > /etc/cron.d/zz'); o=go(); check('@reboot is not a restart','INSTALL_WINDOW_OK' in o,o); sh('rm /etc/cron.d/zz')
    for state,text in (('b false\nb false','전원이 연결돼'),('b true\nb true','뚜껑이')):
        o=go(pre='busctl(){ printf \'(st) "" 0\\ns "ignore"\\n%s\\n\'; }'%state.replace('\n','\\n')); check(text,text in o,o)
    o=go(pre='busctl(){ return 1; }'); check('unreadable power state stops','읽지 못했습니다' in o and 'OK' not in o,o)
    o=go(pre='systemctl(){ case "$*" in "is-active display-manager.service") echo active;; "is-enabled suspend.target") echo static; return 0;; *) command systemctl "$@";; esac; }'); check('desktop without the mask','자동 절전' in o,o)
    check('nothing changed',before==sh('systemctl list-timers --all --no-pager | wc -l; sha256sum /etc/systemd/logind.conf /etc/crontab').stdout)
else:
    b=re.search(r'NB-222b.*?```powershell\n(.*?)```',t,re.S)[1]
    def ps(x):
        pathlib.Path('x.ps1').write_text(x,'utf-8-sig'); p=subprocess.run(['powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File','x.ps1'],capture_output=True); return (p.stdout+p.stderr).decode('utf8','replace')
    def go(h='4',pre=''): return ps("[Console]::OutputEncoding=[Text.Encoding]::UTF8\n"+pre+'\n'+b.replace('<첫 갱신이면 4, 둘째부터는 6>',h))
    flat=lambda o: re.sub(r'\s+','',o)
    U='HKLM:\\SOFTWARE\\Microsoft\\WindowsUpdate\\UX\\Settings'
    first=go(); print(first); check('blank','시간을확인' in flat(go('5')))
    ps("$k='HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\WindowsUpdate\\Auto Update\\RebootRequired'; if(Test-Path $k){Remove-Item $k -Recurse}; $k='HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Component Based Servicing\\RebootPending'; if(Test-Path $k){Remove-Item $k -Recurse}")
    ps("New-Item -Force '%s'|Out-Null; Set-ItemProperty '%s' PauseUpdatesExpiryTime ([DateTime]::UtcNow.AddDays(7).ToString('yyyy-MM-ddTHH:mm:ssZ')); powercfg /change standby-timeout-ac 0; powercfg /change hibernate-timeout-ac 0"%(U,U))
    o=go(); print('CLEAN',o); power='전원이연결' in flat(o); check('calm machine passes','INSTALL_WINDOW_OK' in o or (power and 'INSTALL_NOT_SAFE1' in flat(o)),o)
    for on,off,text in (("powercfg /change standby-timeout-ac 30","powercfg /change standby-timeout-ac 0",'전원을꽂아도절전'),
      ("powercfg /change hibernate-timeout-ac 60","powercfg /change hibernate-timeout-ac 0",'전원을꽂아도최대절전'),
      ("Set-ItemProperty '%s' PauseUpdatesExpiryTime ([DateTime]::UtcNow.AddHours(2).ToString('yyyy-MM-ddTHH:mm:ssZ'))"%U,"Remove-ItemProperty '%s' PauseUpdatesExpiryTime"%U,'멈춰있지않습니다'),
      ("New-Item -Force 'HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\WindowsUpdate\\Auto Update\\RebootRequired'","Remove-Item 'HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\WindowsUpdate\\Auto Update\\RebootRequired'",'재시작이기다리고')):
        ps(on); o=go(); check(text,text in flat(o) and 'INSTALL_WINDOW_OK' not in o,o); ps(off)
    o=go(); check('never paused','멈춰있지않습니다' in flat(o),o)
    o=go(pre='function powercfg.exe { "no" }'); check('unreadable sleep setting stops','읽지못했습니다' in flat(o),o)
print('RESULT bad=%d'%bad); sys.exit(bad>0)
