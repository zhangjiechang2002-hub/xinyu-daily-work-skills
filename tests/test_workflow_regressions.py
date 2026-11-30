"""Offline business-rule regressions; never requires credentials or external data."""
import copy
import csv
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from contextlib import ExitStack

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
import sync_af_export_to_feishu as sync
import run_weekly_game_report as runner
import project_profile as profiles
import refresh_historical_excellent as history


class WorkflowRegressions(unittest.TestCase):
    def setUp(self):
        self.headers=json.loads((ROOT/'assets/template.schema.json').read_text())['headers']
        self.rules=json.loads((ROOT/'assets/ailin2-quality-preset.json').read_text())['quality']['GP']

    def raw(self, **changes):
        row={'Campaign':'MetaAds_DEMO_GP_AEO_新素材', 'Ad':'XXXW-GA_TH_图片0495(真人_互动-擦边_人物展示)_TT优秀素材.mp4',
             '消耗':'201.50','注册人数':'10','首日ROI-lxw':'10%','CPC':'0.37','累计付费roi':'150%'}
        row.update(changes)
        return row

    def test_campaign_channel_and_mode_override_description(self):
        rows,issues,_=sync.normalize_export_rows([self.raw()],self.headers)
        r=rows[0]
        self.assertEqual((r['渠道'],r['模式'],r['素材类型']),('facebook','AEO','图片'))
        self.assertEqual(r['编号'],'XXXW-GA_TH_图片0495')
        self.assertEqual(r['素材方向'],'互动-擦边')
        self.assertEqual(r['新素材'],'新素材')
        self.assertEqual(r['CPC（点击成本）'],.37)
        self.assertAlmostEqual(r['单次注册人数费用'],20.15)
        self.assertEqual(r['后续ROI'],1.5)
        self.assertFalse(issues)

    def test_tiktok_without_mp4_and_mco_mapping(self):
        r=sync.normalize_export_rows([self.raw(Campaign='TikTokAds_DEMO_GP_D0',Ad='视频2033(动漫_互动_测试)')],self.headers)[0][0]
        self.assertEqual((r['渠道'],r['模式']),('tiktok','VO'))
        self.assertEqual(sync.mode_from_ad('MetaAds_DEMO_GP_MCO_视频','facebook'),'VO')
        self.assertEqual(sync._material_type('视频','image.png'),'视频')  # explicit naming beats extension fallback
        self.assertEqual(sync._material_type('unknown','image.png'),'图片')

    def test_zero_only_filter_blank_spend_survives(self):
        raw=[self.raw(消耗='0'),self.raw(Ad='视频2(动漫_互动_示例)',消耗=''),self.raw(Ad='视频3(动漫_互动_示例)',消耗='2')]
        with patch.object(sync,'load_export',return_value=raw):
            result=runner.build_rows(sync,{'platform':'GP','files':[{'path':'unused'}]},self.headers,True)
        self.assertEqual(result[0],3)
        self.assertEqual(result[4],1)
        self.assertEqual([r['cost'] for r in result[1]],[2,None])

    def test_blank_row_does_not_shift_later_roi(self):
        raw=[self.raw(累计付费roi='10%'),{},self.raw(Ad='视频2(动漫_互动_示例)',累计付费roi='250%')]
        with patch.object(sync,'load_export',return_value=raw):
            result=runner.build_rows(sync,{'platform':'GP','files':[{'path':'unused'}]},self.headers,True)
        self.assertEqual(result[0],3)
        self.assertEqual(result[6],1)
        self.assertEqual([r['后续ROI'] for r in result[1]],[.1,2.5])

    def test_platform_mismatch_is_reported(self):
        with patch.object(sync,'load_export',return_value=[self.raw(Campaign='MetaAds_DEMO_IOS_AEO')]):
            result=runner.build_rows(sync,{'platform':'GP','files':[{'path':'unused'}]},self.headers,True)
        self.assertFalse(result[1])
        self.assertTrue(any(i['type']=='platform_mismatch' for i in result[2]))

    def test_mixed_export_keeps_unlabeled_campaign_and_maps_metrics(self):
        raw=[self.raw(),self.raw(Campaign='dianru2_and_th_aeo_test1112',Ad='11月5日-5.mp4',消耗='44.24',**{'付费累计人数':'4','D3-ROI':'0.28','D14-ROI':'0.73','总付费人数成本':'11.06'})]
        with patch.object(sync,'load_export',return_value=raw):
            result=runner.build_rows(sync,{'platform':'GP','files':[{'path':'unused'}]},self.headers,False)
        self.assertEqual((result[0],len(result[1]),result[4]),(2,2,0))
        other=next(r for r in result[1] if 'dianru2' in r['广告系列'])
        self.assertEqual((other['渠道'],other['模式'],other['素材类型']),('', 'AEO','视频'))
        self.assertEqual(other['素材方向'],'dianru2')
        self.assertTrue(any(i.get('field')=='渠道' for i in result[2]))
        self.assertFalse(any(i.get('field')=='素材方向' for i in result[2]))
        self.assertEqual((other['总付费人数'],other['总付费人数成本']),(4,11.06))
        self.assertEqual((other['3日ROI'],other['14日ROI']),(.28,.73))

    def test_classic_analysis_uses_total_payers_and_visual_units(self):
        rows=[{'Ad':'视频1(真人_互动_美女互动01).mp4','素材方向':'互动','cost':100,'首充':10,
               '3日ROI':.3,'7日ROI':.5,'30日ROI':.75,'总付费人数':5,'安装':50,'首日ROI':.1}]
        profile={'quality':{'GP':self.rules}}
        analysis=runner.build_analysis(sync,rows,'GP',profile)
        self.assertEqual((analysis[0]['payer_cost'],analysis[0]['payers']),(20,5))
        output=runner.make_analysis_output('W48 GP',analysis)
        self.assertEqual(output[4][7],'单次付费人数费用')
        self.assertTrue(any(row and row[0]=='可视化图表区' for row in output))
        self.assertTrue(any(row and row[0]=='ROI 趋势折线图 Top10' for row in output))

    def test_quality_strict_boundaries_and_priority(self):
        self.assertIsNone(profiles.code_color({'首日ROI':.09,'3日ROI':.28},self.rules))
        self.assertEqual(profiles.code_color({'首日ROI':.091,'后续ROI':2},self.rules),'green')
        self.assertEqual(profiles.code_color({'后续ROI':1.451,'总付费人数成本':10},self.rules),'blue')
        self.assertEqual(profiles.code_color({'总付费人数成本':29,'CPI':1},self.rules),'yellow')
        self.assertEqual(profiles.code_color({'CPI':2.9,'模式':'AEO'},self.rules),'red')
        self.assertIsNone(profiles.code_color({'CPI':2.9,'模式':'MAI'},self.rules))
        self.assertIsNone(profiles.code_color({'后续ROI':'inf'},self.rules))

    def test_independent_missing_analysis_metrics_do_not_inherit(self):
        item={'d0_roi':.2,'d3_roi':.2,'d7_roi':.4,'payer_cost':None,'cpi':None,'cost':500,'payers':5}
        rules={'roi_green':{},'payer_cost_green_below':None}
        self.assertEqual(runner.score_direction(item,None,500,rules),0)

    def test_roi_is_cost_weighted_and_all_missing_is_blank(self):
        rs=[{'cost':100,'3日ROI':.1},{'cost':300,'3日ROI':.5}]
        self.assertAlmostEqual(runner.inferred_roi_from_cost(rs,'3日ROI'),.4)
        self.assertIsNone(runner.inferred_roi_from_cost([{'cost':100}],'7日ROI'))

    def test_history_filters_and_keeps_biggest_per_channel_code(self):
        rs=[{'渠道':'facebook','编号':'A','cost':201,'首日ROI':.1},
            {'渠道':'facebook','编号':'A','cost':400,'首日ROI':.1},
            {'渠道':'tiktok','编号':'A','cost':300,'后续ROI':1.5},
            {'渠道':'facebook','编号':'B','cost':200,'首日ROI':.1},
            {'渠道':'facebook','编号':'C','cost':500,'总付费人数成本':10}]
        result=history.select_excellent(rs,self.rules,200)
        self.assertEqual([(r['渠道'],r['cost']) for r in result],[('facebook',400),('tiktok',300)])

    def test_sources_exclude_backups_copies_and_summary(self):
        titles=['W44 GP(1026-1101)','M11 IOS(1101-1130)','GP(0701-0721)',
                '备份-M10 GP(1001-1031)','M11 GP(1101-1106)（副本）','GP历史优秀']
        items=[{'title':t,'sheet_id':str(i)} for i,t in enumerate(titles)]
        cfg={'source_sheet_types':['weekly','monthly'],'first_source_month':7}
        self.assertEqual([s['title'] for s,p,m in history.select_sources(items,cfg)],titles[:3])

    def test_sort_month_after_latest_week_and_gp_before_ios(self):
        titles=['W30 IOS(0720-0726)','M7 GP(0701-0731)','模板','W31 GP(0727-0802)',
                'W31 IOS(0727-0802)','GP历史优秀','M7 IOS(0701-0731)']
        items=[{'title':t,'sheet_id':t,'index':i} for i,t in enumerate(titles)]
        self.assertEqual(sync.sorted_sheet_ids(items),['模板','GP历史优秀','W31 GP(0727-0802)',
                        'W31 IOS(0727-0802)','M7 GP(0701-0731)','M7 IOS(0701-0731)','W30 IOS(0720-0726)'])

    def test_readback_failure_does_not_promote_or_delete_existing_sheet(self):
        row={'渠道':'facebook','模式':'AEO','编号':'A','广告系列':'MetaAds_DEMO_GP_AEO',
             'Ad':'视频1(动漫_互动_样例)','cost':201,'首日ROI':.1}
        headers=list(row)
        profile={'project_key':'DEMO','quality':{'GP':self.rules},'analysis_enabled':False}
        config={'template_sheet_id':'template','_project_profile':profile}
        task={'title':'M11 GP(1101-1130)','platform':'GP','files':[]}
        with ExitStack() as stack:
            for name in ['ensure_sheet_row_capacity','clear_template_data','apply_extended_data_format',
                         'apply_ailin2_template_data_format','apply_profile_dropdowns','reset_main_table_filter',
                         'apply_profile_code_highlight','trim_trailing_blank_rows']:
                stack.enter_context(patch.object(runner,name))
            stack.enter_context(patch.object(runner.time,'sleep'))
            stack.enter_context(patch.object(runner,'query_sheets_with_retry',return_value=[
                {'title':task['title'],'sheet_id':'old'},{'title':'模板','sheet_id':'template'}]))
            stack.enter_context(patch.object(runner,'copy_sheet',return_value='staging'))
            stack.enter_context(patch.object(runner,'build_rows',return_value=(1,[row],[],{},0,0,0)))
            deletion=stack.enter_context(patch.object(runner,'delete_sheet'))
            for name in ['ensure_column_capacity','write_rows','update_values','apply_template_layout','apply_quality_highlight']:
                stack.enter_context(patch.object(sync,name))
            stack.enter_context(patch.object(sync,'read_sheet_values',return_value=[['note'],headers]))
            stack.enter_context(patch.object(sync,'verify_rows',side_effect=ValueError('readback mismatch')))
            promotion=stack.enter_context(patch.object(sync,'promote_sheet'))
            with self.assertRaisesRegex(ValueError,'readback mismatch'):
                runner.write_sheet(sync,{},'token',config,task)
            promotion.assert_not_called()
            deletion.assert_not_called()

    def test_successful_promotion_uses_separate_calls_and_keeps_backup(self):
        with patch.object(sync,'_api',return_value={'data':{}}) as request:
            sync.promote_sheet({},'token','staging','M11 GP(1101-1130)','old')
        calls=request.call_args_list
        self.assertEqual(len(calls),2)
        changes=[c.kwargs['json']['requests'] for c in calls]
        self.assertTrue(all(len(batch)==1 for batch in changes))
        previous=changes[0][0]['updateSheet']['properties']
        self.assertEqual(previous['sheetId'],'old')
        self.assertTrue(previous['title'].startswith('备份-'))
        self.assertEqual(changes[1][0]['updateSheet']['properties'],{'sheetId':'staging','title':'M11 GP(1101-1130)'})
        self.assertFalse(any('deleteSheet' in change for batch in changes for change in batch))

    def test_promotion_failure_restores_previous_title_in_third_call(self):
        failure=ValueError('sheetTitle already exists')
        with patch.object(sync,'_api',side_effect=[{},failure,{}]) as request:
            with self.assertRaisesRegex(RuntimeError,'previous title restored') as raised:
                sync.promote_sheet({},'token','staging','Monthly','old')
        self.assertIs(raised.exception.__cause__,failure)
        props=[c.kwargs['json']['requests'][0]['updateSheet']['properties'] for c in request.call_args_list]
        self.assertEqual([p['sheetId'] for p in props],['old','staging','old'])
        self.assertEqual(props[-1],{'sheetId':'old','title':'Monthly'})

    def test_promotion_and_restore_failure_are_reported_without_deletion(self):
        with patch.object(sync,'_api',side_effect=[{},ValueError('promote error'),ValueError('restore error')]) as request:
            with self.assertRaisesRegex(RuntimeError,'Restore failure: ValueError: restore error'):
                sync.promote_sheet({},'token','staging','Monthly','old')
        self.assertEqual(request.call_count,3)
        self.assertTrue(all('deleteSheet' not in c.kwargs['json']['requests'][0] for c in request.call_args_list))

    def test_new_sheet_promotion_needs_only_one_call(self):
        with patch.object(sync,'_api',return_value={}) as request:
            sync.promote_sheet({},'token','staging','Monthly')
        self.assertEqual(request.call_count,1)
        self.assertEqual(request.call_args.kwargs['json']['requests'][0]['updateSheet']['properties'],{'sheetId':'staging','title':'Monthly'})

    def test_cli_dry_run_does_not_require_credentials(self):
        with tempfile.TemporaryDirectory() as d:
            d=Path(d)
            p=json.loads((ROOT/'profiles/new-project.example.json').read_text())
            p.update(project_key='DEMO',destination={'wiki_token':'example-only','template_sheet_id':'example'},excellent={})
            p['quality']['GP']['roi_green']['首日ROI']=.1
            (d/'profile.json').write_text(json.dumps(p))
            row=self.raw()
            with (d/'input.csv').open('w',newline='') as f:
                w=csv.DictWriter(f,fieldnames=list(row));w.writeheader();w.writerow(row)
            task={'game_prefix':'DEMO','project_profile':'profile.json','sheets':[{'title':'M11 GP(1101-1130)','platform':'gp','files':[{'path':'input.csv'}]}]}
            (d/'task.json').write_text(json.dumps(task))
            env=dict(os.environ);env.pop('FEISHU_APP_ID',None);env.pop('FEISHU_APP_SECRET',None);env['PYTHONDONTWRITEBYTECODE']='1'
            result=subprocess.run([sys.executable,str(ROOT/'scripts/run_weekly_game_report.py'),'--config',str(d/'task.json'),'--dry-run'],capture_output=True,text=True,env=env)
            self.assertEqual(result.returncode,0,result.stderr)
            parsed=json.loads(result.stdout)
            self.assertTrue(parsed['dry_run'])
            self.assertEqual(parsed['results'][0]['written_rows'],1)


if __name__=='__main__':unittest.main()
