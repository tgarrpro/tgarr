"""Read-only Debrid download activity for the Downloads page."""
import html
import debrid_config
import debrid_view

BUSY={'pending','adding','waiting','checking','selecting','ready','downloading','reconciling'}
LABEL={'pending':'queued','adding':'queued','waiting':'waiting','checking':'checking',
       'selecting':'checking','ready':'queued','downloading':'downloading','completed':'completed',
       'paused':'paused','failed':'failed','ambiguous':'failed','reconciling':'checking'}

async def load(conn):
    cfg=await debrid_config.load_all(conn)
    active=debrid_config.active(cfg)
    if not active:return False,[]
    bindings=[x['binding'] for x in debrid_config.known(cfg)]
    rows=await conn.fetch('''SELECT info_hash,name,category,state,total_bytes,completed_bytes,content_path,
        created_at,finished_at,provider,account_fingerprint,provider_queued,awaiting_choice,
        (state='completed' AND files IS NOT NULL AND chosen IS NOT NULL
          AND jsonb_array_length(files)>jsonb_array_length(chosen)) AS more FROM debrid_jobs WHERE state<>'deleted'
        AND EXISTS(SELECT 1 FROM unnest($1::text[],$2::text[]) p(provider,fingerprint)
          WHERE p.provider=debrid_jobs.provider AND p.fingerprint=debrid_jobs.account_fingerprint)
        ORDER BY created_at DESC LIMIT 100''',[x[0] for x in bindings],[x[1] for x in bindings])
    return True,_fold(rows,{x['binding'] for x in active})


def _fold(rows,enabled):
    result=[]
    for row in rows:
        item=dict(row)
        # held in the provider's own queue: that is waiting, not an error
        if item['state'] in ('ambiguous','reconciling') and item.get('provider_queued'): item['state']='waiting'
        # a pack for tgarr's own shelves that waits for someone to choose its files
        if item['state']=='ready' and item.get('awaiting_choice'): item['state']='paused'; item['choose']=True
        if (item['provider'],item['account_fingerprint']) not in enabled and item['state'] not in ('completed','failed','ambiguous'):
            item['state']='paused'
        try:
            view=debrid_view.torrent(item,'/downloads')
        except ValueError:
            continue
        state=item['state']
        if view['state']=='error':state='failed'
        result.append({'name':view['name'],'provider':item['provider'],'category':item['category'],'hash':item['info_hash'],'choose':bool(item.get('choose')),'more':bool(item.get('more')),'pack':bool(item.get('pack')),
                       'state':state,'total':view['total_size'],'done':view['completed'],'progress':view['progress']})
    return result


# The list is cut into pages and can be narrowed, so that a thousand jobs stay usable.
SHOW=('all','active','completed','failed')
_FAILED="(state='failed' OR (state='ambiguous' AND NOT provider_queued))"
_GROUP={'all':'true','completed':"state='completed'",'failed':_FAILED,'active':f"(state<>'completed' AND NOT {_FAILED})"}
PAGE=50


async def page(conn,q=None,show='all',offset=0,limit=PAGE):
    """(turned on, one page of jobs, {'counts': by group, 'total': in this view, 'busy': still working})."""
    cfg=await debrid_config.load_all(conn)
    active=debrid_config.active(cfg)
    if not active:return False,[],{'counts':{k:0 for k in SHOW},'total':0,'busy':0}
    if show not in SHOW: show='all'
    limit=min(max(int(limit),1),200); offset=max(int(offset),0)
    q=' '.join((q or '').split())[:100]
    bindings=[x['binding'] for x in debrid_config.known(cfg)]
    mine=("state<>'deleted' AND EXISTS(SELECT 1 FROM unnest($1::text[],$2::text[]) p(provider,fingerprint) "
          "WHERE p.provider=debrid_jobs.provider AND p.fingerprint=debrid_jobs.account_fingerprint) "
          "AND ($3='' OR position(lower($3) IN lower(coalesce(name,'')))>0)")
    args=([x[0] for x in bindings],[x[1] for x in bindings],q)
    counts=await conn.fetchrow(f"""SELECT count(*) AS "all",count(*) FILTER(WHERE {_GROUP['active']}) AS active,
        count(*) FILTER(WHERE state='completed') AS completed,count(*) FILTER(WHERE {_FAILED}) AS failed,
        count(*) FILTER(WHERE state=ANY($4::text[])) AS busy FROM debrid_jobs WHERE {mine}""",*args,sorted(BUSY))
    # what is still working first, then what failed, then what is done; the newest first in each
    rows=await conn.fetch(f"""SELECT info_hash,name,category,state,total_bytes,completed_bytes,content_path,
        created_at,finished_at,provider,account_fingerprint,provider_queued,awaiting_choice,files IS NOT NULL AS pack,
        (state='completed' AND files IS NOT NULL AND chosen IS NOT NULL
          AND jsonb_array_length(files)>jsonb_array_length(chosen)) AS more FROM debrid_jobs
        WHERE {mine} AND {_GROUP[show]}
        ORDER BY (CASE WHEN state='completed' THEN 2 WHEN {_FAILED} THEN 1 ELSE 0 END),created_at DESC,info_hash
        LIMIT $4 OFFSET $5""",*args,limit,offset)
    info={'counts':{k:counts[k] for k in SHOW},'total':counts[show],'busy':counts['busy'],'show':show,'q':q,
          'offset':offset,'limit':limit}
    return True,_fold(rows,{x['binding'] for x in active}),info


def bar(info,translate):
    """What narrows the list: a box for a name, and the groups with how many each holds."""
    names={'all':'All','active':'active','completed':'completed','failed':'failed'}
    chips=''.join(
        '<a class="pill'+(' accent' if key==info['show'] else '')+'" href="/downloads?tab=debrid&amp;show='+key
        +('&amp;q='+html.escape(_quote(info['q'])) if info['q'] else '')+'">'
        +html.escape(translate(names[key]))+' '+format(info['counts'][key],',')+'</a>' for key in SHOW)
    return ('<form method="get" action="/downloads" class="debrid-bar"><input type="hidden" name="tab" value="debrid">'
            '<input type="hidden" name="show" value="'+html.escape(info['show'])+'">'
            '<input type="search" name="q" value="'+html.escape(info['q'],quote=True)+'" placeholder="'
            +html.escape(translate('filter'),quote=True)+'">'+chips+'</form>')


def _quote(text):
    import urllib.parse
    return urllib.parse.quote(text,safe='')


def render(rows,translate,fmt_size):
    if not rows:
        return '<div class="empty-state"><div>'+html.escape(translate('nothing here yet'))+'</div></div>'
    items=[]
    for r in rows:
        state=r['state']; label=translate(LABEL.get(state,'failed'))
        choose=''
        if r.get('choose'):
            label=translate('choose files')
            choose=(' <a class="pill accent" href="/downloads/debrid/'+html.escape(r['hash'])+'/files">'
                    +html.escape(translate('choose files'))+' &rarr;</a>')
        elif r.get('more') or r.get('pack'):
            # every pack on the shelves keeps the way to its files; where some were left out, more can be taken
            choose=(' <a class="pill" href="/downloads/debrid/'+html.escape(r['hash'])+'/files">'
                    +html.escape(translate('more files' if r.get('more') else 'files'))+' &rarr;</a>')
        cls={'completed':'ok','failed':'bad','ambiguous':'bad','downloading':'accent','paused':'muted'}.get(state,'warn')
        name=html.escape(r['name']);provider=html.escape(r['provider'])
        category=html.escape(r['category'] or '')
        meta=' &middot; '.join(x for x in (provider,category,fmt_size(r['total']) if r['total'] else '') if x)
        meta=('<span>'+meta+'</span>') if meta else ''
        progress=''
        if state=='downloading' and r['total']:          # a bar for what is moving; a finished job says so in one word
            pct=min(100,max(0,r['progress']*100))
            progress=(f'<div class="dl-progress"><div class="dl-progress-bar"><div class="dl-progress-fill" style="width:{pct:.1f}%"></div></div>'
                      f'<div class="dl-progress-meta">{pct:.1f}% &middot; {fmt_size(r["done"])} / {fmt_size(r["total"])}</div></div>')
        items.append(f'<div class="dl-item debrid-item"><div class="icon" aria-hidden="true">&#8595;</div>'
                     f'<div class="info"><div class="name">{name}</div>'
                     f'<div class="meta"><span class="pill {cls}">{html.escape(label)}</span>{meta}{choose}</div>{progress}</div></div>')
    style=('''<style>
.debrid-item .info{min-width:0}
.debrid-item .name{overflow-wrap:anywhere}
.debrid-item .dl-progress{max-width:720px}
.debrid-item{padding-top:10px;padding-bottom:10px}
.debrid-bar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:0 0 14px}
.debrid-bar input[type=search]{box-sizing:border-box;height:38px;min-width:220px;padding:7px 12px;border:1px solid var(--border);border-radius:8px;background:var(--surface);color:var(--fg);font:inherit}
@media(max-width:480px){.debrid-item{grid-template-columns:24px minmax(0,1fr);gap:12px;padding:14px}}
</style>''')
    return style+'<div class="dl-list">'+''.join(items)+'</div>'
