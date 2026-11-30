"""Rebuild both platform summaries from configured weekly/monthly source sheets."""
from __future__ import annotations
import argparse
import json
import re
from pathlib import Path
from project_profile import load_profile, apply_profile, code_color, validate_active_quality
import sync_af_export_to_feishu as sync
import run_weekly_game_report as runner

SOURCE = re.compile(r'^(?:(W\d+|M\d+)\s+)?(GP|IOS)\s*[（(](\d{4})[-－](\d{4})[）)]$', re.I)


def select_sources(items, config):
    selected=[]
    for item in items:
        m=SOURCE.fullmatch(item['title'])
        if not m:
            continue
        kind='monthly' if (m[1] or '').upper().startswith('M') else 'weekly'
        if kind not in config['source_sheet_types']:
            continue
        month=int(m[3][:2])
        if month < config['first_source_month']:
            continue
        selected.append((item, m[2].upper(), month))
    return selected


def select_excellent(records, rules, spend_gt):
    best={}
    for row in records:
        spend=sync._number(row.get('cost'))
        if spend is None or spend <= spend_gt or code_color(row,rules) not in {'green','blue'}:
            continue
        channel=str(row.get('渠道') or '').strip().lower()
        code=str(row.get('编号') or '').strip()
        if not channel or not code:
            raise ValueError('Historical excellent candidate has no channel/code')
        key=(channel,code)
        if key not in best or spend>sync._number(best[key]['cost']):
            best[key]=dict(row,渠道=channel)
    return sorted(best.values(),key=lambda r:sync._number(r['cost']),reverse=True)


def refresh(config_path, dry_run=False):
    task=json.loads(config_path.read_text(encoding='utf-8'))
    profile=load_profile(task,config_path)
    if profile is None or profile.get('validated') is not True:
        raise ValueError('Independent validated project profile required')
    cfg=profile.get('excellent',{}).get('historical',{})
    if not cfg.get('refresh_script'):
        return {'skipped':True,'reason':'not configured'}
    headers=sync.token_headers()
    token=cfg.get('spreadsheet_token') or runner.resolve_destination(sync,headers,apply_profile(task,profile))
    items=sync.query_sheets(headers,token)
    sources=select_sources(items,cfg)
    if not sources:
        raise ValueError('No historical sources match configuration')
    template_values=sync.read_sheet_values(headers,token,cfg['template_sheet_id'],end_row=2)
    target_headers=[]
    for value in template_values[1]:
        if not value:break
        target_headers.append(str(value))
    if '月份' not in target_headers:target_headers.insert(0,'月份')
    records={'GP':[],'IOS':[]}
    for item,platform,month in sources:
        vs=sync.read_sheet_values(headers,token,item['sheet_id'],end_row=item.get('grid_properties',{}).get('row_count',2000))
        if len(vs)<2:continue
        source_headers=[]
        for value in vs[1]:
            if not value:break
            source_headers.append(str(value))
        if not {'Ad','编号','cost','渠道'}.issubset(source_headers):
            raise ValueError('Source headers are incomplete: '+item['title'])
        for values in vs[2:]:
            row=dict(zip(source_headers,values))
            if row.get('Ad'):
                row['月份']=f'{month}月'
                records[platform].append(row)
    planned={}
    for platform in ('GP','IOS'):
        validate_active_quality(profile,platform)
        planned[platform]=select_excellent(records[platform],profile['quality'][platform],cfg['spend_gt'])
        if not planned[platform] and not cfg.get('allow_empty',False):
            raise ValueError('Empty historical summary; check sources before replacing '+platform)
    if dry_run:return {'sources':len(sources),'planned_rows':{p:len(v) for p,v in planned.items()}}
    results=[]
    for platform,rows in planned.items():
        title=cfg['titles'][platform]
        existing=next((s['sheet_id'] for s in items if s['title']==title),None)
        sid=runner.copy_sheet(sync,headers,token,cfg['template_sheet_id'],'待核验-汇总-'+platform)
        runner.ensure_sheet_row_capacity(headers,token,sid,max(len(rows)+3,900))
        sync.ensure_column_capacity(headers,token,sid,max(52,len(target_headers)))
        runner.clear_template_data(sync,headers,token,sid,900)
        sync.update_values(headers,token,f'{sid}!A2:{sync.column_letter(len(target_headers))}2',[target_headers])
        pairs=[(i,[r.get(h) for h in target_headers]) for i,r in enumerate(rows,3)]
        sync.write_rows(headers,token,sid,pairs)
        runner.apply_ailin2_template_data_format(sync,headers,token,sid,target_headers,len(rows)+2)
        hp=dict(profile);hp['dropdowns']=dict(profile.get('dropdowns',{}),月份=sorted({r['月份'] for r in rows}))
        runner.apply_profile_dropdowns(sync,headers,token,sid,target_headers,len(rows)+2,hp)
        ranges=runner.profile_quality_cell_ranges(sync,pairs,target_headers,sid,platform,profile)
        sync.apply_quality_highlight(headers,token,sid,[],ranges)
        runner.apply_profile_code_highlight(sync,headers,token,sid,pairs,target_headers,platform,profile)
        sync.update_pull_note(headers,token,sid,runner.datetime.now().strftime('%Y-%m-%d %H:%M'),platform)
        verification=sync.verify_rows(headers,token,sid,target_headers,rows)
        sync.promote_sheet(headers,token,sid,title,existing)
        results.append({'title':title,'sheet_id':sid,'written_rows':len(rows),'verification':verification})
    sync.sort_week_sheets(headers,token)
    return {'sources':len(sources),'results':results}


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--config',type=Path,required=True)
    parser.add_argument('--dry-run',action='store_true',help='Read Feishu sources and plan without writing')
    args=parser.parse_args()
    print(json.dumps(refresh(args.config.resolve(),args.dry_run),ensure_ascii=False,indent=2))
