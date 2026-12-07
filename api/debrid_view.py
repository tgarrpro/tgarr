"""Read-only qBittorrent-style status derived from local Debrid jobs."""
import os
import re
from datetime import datetime,timezone

_HASH=re.compile(r'^[0-9a-f]{40}$')
_STATES={'pending':'metaDL','adding':'metaDL','waiting':'metaDL','checking':'metaDL','selecting':'metaDL','ready':'queuedDL',
         'downloading':'downloading','completed':'pausedUP','paused':'pausedDL',
         'failed':'error','ambiguous':'error','reconciling':'checkingDL'}


def _epoch(value):
    if not isinstance(value,datetime): return 0
    if value.tzinfo is None: value=value.replace(tzinfo=timezone.utc)
    return max(0,int(value.timestamp()))


def torrent(job,download_root):
    h=job.get('info_hash'); state=job.get('state')
    if not isinstance(h,str) or not _HASH.fullmatch(h) or state not in _STATES:
        raise ValueError('invalid job')
    if not isinstance(download_root,str) or not os.path.isabs(download_root): raise ValueError('invalid root')
    root=os.path.realpath(download_root)
    name=job.get('name') if isinstance(job.get('name'),str) else None
    category=job.get('category') if isinstance(job.get('category'),str) else ''
    total=job.get('total_bytes'); done=job.get('completed_bytes')
    total=total if type(total) is int and 0<=total<2**63 else 0
    done=done if type(done) is int and 0<=done<2**63 else 0
    done=min(done,total) if total else 0
    path=job.get('content_path'); content=''
    if isinstance(path,str) and path and not os.path.isabs(path):
        candidate=os.path.realpath(os.path.join(root,path))
        job_root=os.path.join(root,'tgarr','debrid-'+h)
        if os.path.realpath(job_root)==job_root and (candidate==job_root or candidate.startswith(job_root+os.sep)):
            content=candidate
    qstate=_STATES[state]
    if state=='completed' and (not content or not os.path.exists(content)): qstate='error'
    progress=(done/total if total else 0.0)
    # A torrent the provider had to download first: its half of the way is the provider's own
    # progress, the other half is the download from the provider to this machine. Sonarr and
    # Radarr work the percentage out from the size, so the provider's size stands in until
    # the real one is known. A cached torrent has no provider progress and is not changed.
    at_provider=job.get('provider_progress'); told=job.get('provider_bytes')
    if type(at_provider) in (int,float) and 0<=at_provider<=100 and state not in ('completed','failed','ambiguous'):
        if not total and type(told) is int and 0<told<2**63: total=told
        local=state in ('ready','downloading') or done>0
        progress=0.5+0.5*progress if local else at_provider/200
        done=int(total*progress)
        if qstate=='metaDL' and at_provider>0: qstate='downloading'
    if state=='completed' and qstate!='error': progress=1.0; done=total
    return {'hash':h,'name':name or h,'category':category,'state':qstate,'progress':progress,
        'size':total,'total_size':total,'completed':done,'amount_left':max(0,total-done),
        'save_path':root,'content_path':content,'added_on':_epoch(job.get('created_at')),
        'completion_on':_epoch(job.get('finished_at')),'dlspeed':0,'upspeed':0,'ratio':0.0,
        # A zero share limit tells *arr that no seeding is required, so a
        # completed local download can be moved and cleaned up after import.
        'ratio_limit':0.0,'seeding_time_limit':-2,'inactive_seeding_time_limit':-2,'eta':8640000,
        'num_seeds':0,'num_leechs':0,'priority':0,'seq_dl':False,'f_l_piece_prio':False,
        'force_start':False,'tracker':'','tags':''}
