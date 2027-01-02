"""Classify the exact NB-213/214 output in the short-lived synthetic lab."""
import re


def classify(stage,code,text):
    lines=text.splitlines()
    if stage=='S0':
        if code==0 and any(x.startswith('WAL_STATS_OK ') for x in lines):
            return 'confirmed'
        if code==3 and sum(bool(re.fullmatch(r'WAL_STATS_SHORT [0-9]+\.[0-9]시간 더 기다려야 합니다',x)) for x in lines)==1:
            return 'stats-short'
        raise ValueError('unexpected S0 failure')
    row,=[m.groups() for line in lines if (m:=re.fullmatch(
        r'단계 ([A-Za-z0-9]+) 상태 ([a-z-]+) 통계 ([0-9.]+)시간 DB 디스크 ([0-9.]+)GiB WAL 디스크 ([0-9.]+)GiB 보관 실패 ([0-9]+)건 WAL 디스크가 DB 디스크와 (같음|다름)',line))]
    state={'S1':{'off','on-after-restart'},'confirm':{'on'}}.get(stage,{'on-after-restart'})
    if row[0]!=stage or row[1] not in state or int(row[5])!=0 or min(map(float,row[3:5]))<=2:
        raise ValueError('state, failures or disk floor')
    refused=[x for x in lines if x.startswith('중단:')]
    if code==3 and len(refused)==1 and re.fullmatch(r'중단: 하루 WAL 양을 아직 잴 수 없습니다\. 통계가 [0-9.]+시간째입니다\. [0-9.]+시간 더 기다려야 합니다',refused[0]) and float(row[2])<24:
        return ('stats-short',*row)
    mark={'S1':'CAPACITY_PROVISIONAL_OK SINCE=', 'confirm':'CAPACITY_CONFIRMED enough=true'}.get(stage,'CAPACITY_STILL_OK '+stage)
    if code==0 and not refused and any(line.startswith(mark) for line in lines):
        return ('confirmed',*row)
    raise ValueError('unexpected capacity result')


def capacity(row):
    if row['enough'] is False:
        raise ValueError('insufficient capacity')
    if row['enough'] is True:
        return
    missing=set(row['unmeasured'])
    if (row['enough'] is not None or not missing.intersection({'walPerDay','backup'})
        or missing-{'walPerDay','backup','keptWithoutBreakSince','recoverableSince'}
        or ('walPerDay' in missing)!=(row['walPerDayBytes'] is None)
        or ('backup' in missing)!=(row['backupBytes'] is None)):
        raise ValueError('unexpected capacity gap')
