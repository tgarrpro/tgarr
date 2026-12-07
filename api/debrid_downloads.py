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
    enabled={x['binding'] for x in active}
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
        result.append({'name':view['name'],'provider':item['provider'],'category':item['category'],'hash':item['info_hash'],'choose':bool(item.get('choose')),'more':bool(item.get('more')),
                       'state':state,'total':view['total_size'],'done':view['completed'],'progress':view['progress']})
    return True,result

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
        elif r.get('more'):
            choose=(' <a class="pill" href="/downloads/debrid/'+html.escape(r['hash'])+'/files">'
                    +html.escape(translate('more files'))+' &rarr;</a>')
        cls={'completed':'ok','failed':'bad','ambiguous':'bad','downloading':'accent','paused':'muted'}.get(state,'warn')
        name=html.escape(r['name']);provider=html.escape(r['provider'])
        category=html.escape(r['category'] or '')
        meta=' &middot; '.join(x for x in (provider,category,fmt_size(r['total']) if r['total'] else '') if x)
        meta=('<span>'+meta+'</span>') if meta else ''
        progress=''
        if state in ('downloading','completed') and r['total']:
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
@media(max-width:480px){.debrid-item{grid-template-columns:24px minmax(0,1fr);gap:12px;padding:14px}}
</style>''')
    return style+'<div class="dl-list">'+''.join(items)+'</div>'
