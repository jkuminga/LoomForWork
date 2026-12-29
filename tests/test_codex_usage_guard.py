import copy
import os
import sys
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from src.harness import auto_run, codex_usage, schema_history, state_store
from src.harness.control_center.app import create_app


def limits(five=80, week=70, allowed=True):
    return {"ordinaryUsageAllowed": allowed, "rateLimits": {"limitId": "codex",
        "primary": {"usedPercent": five, "windowDurationMins": 300},
        "secondary": {"usedPercent": week, "windowDurationMins": 10080},
        "credits": {"hasCredits": True, "unlimited": False, "balance": "100"}}}


class QuotaDecisionTests(unittest.TestCase):
    def test_independent_thresholds_and_inclusive_boundary(self):
        for five, week, thresholds, word in [
            (90, 20, (10, 5), "5시간"), (20, 95, (10, 5), "주간"),
            (91, 96, (10, 5), "5시간"), (99, 99, (1, 1), "주간")]:
            with self.subTest(five=five, week=week):
                self.assertIn(word, codex_usage.pause_reason(limits(five, week), *thresholds))
        self.assertIsNone(codex_usage.pause_reason(limits(89, 94), 10, 5))

    def test_credit_balance_never_overrides_the_guard(self):
        self.assertIsNotNone(codex_usage.pause_reason(limits(100, 100), 10, 10))
        self.assertIn("기본 제공량", codex_usage.pause_reason(limits(0, 0, False), 10, 10))
        self.assertIsNotNone(codex_usage.pause_reason(limits(0, 0, None), 10, 10))

    def test_fail_closed_on_missing_invalid_or_unrelated_windows(self):
        for field in (None, True, "90", float('nan'), float('inf'), -1, 101):
            value=limits(); value['rateLimits']['primary']['usedPercent']=field
            self.assertIsNotNone(codex_usage.pause_reason(value, 10, 10))
        for value in ({}, {"ordinaryUsageAllowed": True}, limits()):
            value=copy.deepcopy(value)
            if value.get('rateLimits'): value['rateLimits']['secondary']=None
            self.assertIsNotNone(codex_usage.pause_reason(value, 10, 10))
        value=limits();value['rateLimits']['limitId']='other'
        self.assertIsNotNone(codex_usage.pause_reason(value, 10, 10))

    def test_match_window_duration_not_primary_secondary_order(self):
        value=limits(90, 20);b=value['rateLimits'];b['primary'],b['secondary']=b['secondary'],b['primary']
        self.assertIn('5시간',codex_usage.pause_reason(value,10,10))

    def test_multi_bucket_codex_takes_precedence(self):
        value=limits(0,0);value['rateLimitsByLimitId']={'codex':limits(95,0)['rateLimits']}
        self.assertIn('5시간',codex_usage.pause_reason(value,10,10))


class CodexQuotaProtocolTests(unittest.TestCase):
    def test_stdio_query_never_starts_a_model_turn(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);log=root/'methods.jsonl';cli=root/'codex'
            cli.write_text('#!'+sys.executable+'\n'+"""
import json,sys
from pathlib import Path
for line in sys.stdin:
    message=json.loads(line)
    with (Path(__file__).parent/'methods.jsonl').open('a') as log:
        log.write(json.dumps(message)+'\\n')
    method=message['method']
    if method not in ('initialize','initialized','account/rateLimits/read'):
        raise RuntimeError('Unexpected model request')
    if 'id' in message:
        result={} if method=='initialize' else {'ordinaryUsageAllowed':True,'rateLimits':{}}
        print(json.dumps({'id':message['id'],'result':result}),flush=True)
""")
            cli.chmod(0o755)
            with patch.dict(os.environ,{'PATH':str(root)+os.pathsep+os.environ['PATH']}):
                result=codex_usage.read_account_limits(root)
            self.assertTrue(result['ordinaryUsageAllowed'])
            methods=[json.loads(line)['method'] for line in log.read_text().splitlines()]
            self.assertEqual(methods,['initialize','initialized','account/rateLimits/read'])


class UsageGuardIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db=self.root/'state.db'; state_store.initialize_database(self.db)
        self.wi=state_store.create_ready_work_item(title='Usage',kind='verification',goal='Verify quota guard',
            next_action='Verify',acceptance_criteria=['Verified'],actor='test',database_path=self.db)['id']

    def session(self, enabled=True):
        return auto_run.queue_session(self.db,[(self.wi,'model')],self.root,
            usage_guard_enabled=enabled,five_hour_min_remaining=12,weekly_min_remaining=7)

    def test_api_persists_settings_and_rejects_invalid_values(self):
        client=self.enterContext(TestClient(create_app(self.db,project_root=self.root)))
        payload={'items':[{'work_item_id':self.wi,'model':'model'}], 'usage_guard_enabled':True,
                 'five_hour_min_remaining':12,'weekly_min_remaining':7}
        with patch('src.harness.control_center.auto_run_api._launch_worker'):
            for key,value in [('five_hour_min_remaining',0),('weekly_min_remaining',100),('weekly_min_remaining',True),('five_hour_min_remaining',1.5),('usage_guard_enabled','false')]:
                self.assertEqual(client.post('/api/auto-run/sessions',json={**payload,key:value}).status_code,422)
            response=client.post('/api/auto-run/sessions',json=payload)
        self.assertEqual(response.status_code,201)
        for key in ('usage_guard_enabled','five_hour_min_remaining','weekly_min_remaining'):
            self.assertEqual(response.json()[key],payload[key])
        self.assertEqual(client.get('/api/auto-run/sessions/'+response.json()['id']).json()['weekly_min_remaining'],7)

    def test_new_console_session_defaults_enabled_and_can_be_disabled(self):
        for enabled in (None, False):
            with self.subTest(enabled=enabled):
                wi=state_store.create_ready_work_item(title='Toggle',kind='verification',goal='Toggle guard',
                    next_action='Verify',acceptance_criteria=['Verified'],actor='test',database_path=self.db)['id']
                payload={'items':[{'work_item_id':wi,'model':'model'}]}
                if enabled is not None: payload['usage_guard_enabled']=enabled
                client=self.enterContext(TestClient(create_app(self.db,project_root=self.root)))
                with patch('src.harness.control_center.auto_run_api._launch_worker'):
                    response=client.post('/api/auto-run/sessions',json=payload)
                self.assertEqual(response.status_code,201)
                self.assertEqual(bool(response.json()['usage_guard_enabled']),enabled is not False)
                self.assertEqual(response.json()['five_hour_min_remaining'],10)
                self.assertEqual(response.json()['weekly_min_remaining'],10)

    def test_enabled_guard_with_available_quota_reaches_model_launch(self):
        sid=self.session();auto_run._claim_queued_session(self.db,sid)
        with patch.object(codex_usage,'read_account_limits',return_value=limits()) as read, \
             patch.object(auto_run,'_check_branch'), patch.object(auto_run,'_clean_base',return_value='base'), \
             patch.object(auto_run.subprocess,'Popen',side_effect=OSError('mock model launch')) as launch:
            with self.assertRaisesRegex(OSError,'mock model launch'):
                auto_run.run_turn(self.db,sid,self.wi)
        read.assert_called_once();launch.assert_called_once()

    def test_disabled_skips_usage_query(self):
        sid=self.session(False); auto_run._claim_queued_session(self.db,sid)
        with patch.object(codex_usage,'read_account_limits') as read:
            auto_run._check_usage_guard(self.db,sid,self.wi,final_check=False)
        read.assert_not_called()

    def test_allowed_query_runs_without_sqlite_write_lock(self):
        sid=self.session();auto_run._claim_queued_session(self.db,sid)
        def read(_):
            with sqlite3.connect(self.db,timeout=.1) as db:
                db.execute('BEGIN IMMEDIATE');db.rollback()
            return limits()
        with patch.object(codex_usage,'read_account_limits',side_effect=read):
            auto_run._check_usage_guard(self.db,sid,self.wi,final_check=False)

    def test_guard_pauses_main_without_creating_run_or_model_process(self):
        sid=self.session()
        with patch('sys.argv',['auto_run','--start-session',sid]), \
             patch.object(auto_run.shared_paths,'state_database_from_environment',return_value=self.db), \
             patch.object(auto_run,'_console_codex_args',return_value=[]), \
             patch.object(auto_run,'_progress_snapshot',return_value=()), \
             patch.object(auto_run,'_worker_identity',return_value=auto_run._worker_identity()), \
             patch.object(codex_usage,'read_account_limits',return_value=limits(88,0)), \
             patch.object(auto_run.subprocess,'Popen') as launch:
            auto_run.main()
        launch.assert_not_called()
        with state_store._transaction(self.db) as db:
            session=db.execute('SELECT * FROM auto_run_sessions WHERE id=?',(sid,)).fetchone()
            self.assertEqual(session['status'],'paused');self.assertIn('5시간',session['pause_reason'])
            self.assertEqual(db.execute('SELECT COUNT(*) FROM runs').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM auto_run_execution_requests').fetchone()[0],0)

    def test_final_check_pending_request_cancelled_and_rechecked_after_resume(self):
        sid=self.session();auto_run._claim_queued_session(self.db,sid)
        with state_store._transaction(self.db) as db:
            item=auto_run._owned_ready_item(db,sid,self.wi)
            request=auto_run._register_request(db,item,'final_check')
            db.execute("UPDATE auto_run_sessions SET status='queued',worker_pid=NULL,worker_process_started_at=NULL WHERE id=?",(sid,))
        with patch('sys.argv',['auto_run','--start-session',sid]), \
             patch.object(auto_run.shared_paths,'state_database_from_environment',return_value=self.db), \
             patch.object(auto_run,'_console_codex_args',return_value=[]), \
             patch.object(auto_run,'_progress_snapshot',return_value=()), \
             patch.object(auto_run,'_worker_identity',return_value=auto_run._worker_identity()), \
             patch.object(codex_usage,'read_account_limits',return_value=limits(0,95)), \
             patch.object(auto_run.subprocess,'Popen') as launch:
            auto_run.main()
        launch.assert_not_called()
        with state_store._transaction(self.db) as db:
            row=db.execute('SELECT status,run_id FROM auto_run_execution_requests WHERE id=?',(request,)).fetchone()
            self.assertEqual(tuple(row),('cancelled',None))
        auto_run.resume_session(self.db,sid)
        with patch.object(codex_usage,'read_account_limits',return_value=limits()) as read:
            auto_run._check_usage_guard(self.db,sid,self.wi,final_check=False)
        read.assert_called_once()

    def test_query_failure_is_an_explicit_pause_reason(self):
        sid=self.session();auto_run._claim_queued_session(self.db,sid)
        for error in (TimeoutError('timeout'),OSError('missing codex'),RuntimeError('unavailable')):
            with patch.object(codex_usage,'read_account_limits',side_effect=error):
                with self.assertRaisesRegex(auto_run._StopRequested,'조회하지 못해'):
                    auto_run.run_turn(self.db,sid,self.wi)

    def test_v2_upgrade_preserves_existing_session_and_defaults_disabled(self):
        with sqlite3.connect(':memory:') as db, sqlite3.connect(':memory:') as fresh:
            db.executescript(schema_history.BASELINE.read_text())
            db.executescript((schema_history.DIRECTORY/'migrations/001-to-002.sql').read_text())
            db.execute("INSERT INTO auto_run_sessions(id,status,worktree_path,created_at,updated_at) VALUES('old','paused','/tmp/old','then','then')");db.commit()
            columns=[r[1] for r in db.execute('PRAGMA table_info(auto_run_sessions)')]
            before=db.execute('SELECT * FROM auto_run_sessions').fetchone()
            schema_history.initialize(db);schema_history.initialize(fresh)
            self.assertEqual(schema_history.fingerprint(db),schema_history.fingerprint(fresh))
            self.assertEqual(db.execute('SELECT '+','.join(columns)+' FROM auto_run_sessions').fetchone(),before)
            self.assertEqual(db.execute('SELECT usage_guard_enabled,five_hour_min_remaining,weekly_min_remaining FROM auto_run_sessions').fetchone(),(0,10,10))
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(),[])


if __name__=='__main__':unittest.main()
