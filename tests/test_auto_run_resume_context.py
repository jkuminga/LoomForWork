import json
import shlex
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from src.harness import auto_run, schema_history, state_store
from src.harness.control_center.app import create_app
from src.harness.hooks import user_prompt_submit


class ResumeContextTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db = self.root / 'state.db'
        state_store.initialize_database(self.db)
        self.wi = state_store.create_ready_work_item(title='Resume', kind='verification', goal='Continue safely',
            next_action='Check', acceptance_criteria=['Verified'], actor='test', database_path=self.db)['id']
        self.session = auto_run.create_session(self.db, self.wi, 'model', self.root)
        self.client = self.enterContext(TestClient(create_app(self.db, project_root=self.root)))

    def row(self, table, where='', args=()):
        with state_store._transaction(self.db) as db:
            return dict(db.execute(f'SELECT * FROM {table} '+where, args).fetchone())

    def reserve(self, kind='work'):
        with state_store._transaction(self.db) as db:
            return auto_run._register_request(db, auto_run._owned_ready_item(db,self.session,self.wi),kind)

    def pause(self):
        with state_store._transaction(self.db) as db:
            auto_run._pause_session(db,self.session,'Manual intervention')

    def test_web_resume_persists_context_before_worker_and_consumes_only_first_request(self):
        self.pause()
        with patch('src.harness.control_center.auto_run_api._launch_worker') as launch:
            response=self.client.post(f'/api/auto-run/sessions/{self.session}/resume')
            self.assertEqual(response.status_code,200)
            self.assertEqual(self.row('auto_run_sessions')['resume_context_pending'],1)
            self.assertEqual(self.client.post(f'/api/auto-run/sessions/{self.session}/resume').status_code,409)
            launch.assert_called_once()
        auto_run._claim_queued_session(self.db,self.session)
        first=self.reserve()
        self.assertEqual(self.row('auto_run_execution_requests')['is_resume'],1)
        self.assertEqual(self.row('auto_run_sessions')['resume_context_pending'],0)
        with state_store._transaction(self.db) as db:
            db.execute("UPDATE auto_run_execution_requests SET status='closed' WHERE id=?",(first,))
        second=self.reserve()
        self.assertEqual(self.row('auto_run_execution_requests','WHERE id=?',(second,))['is_resume'],0)

    def test_cancel_before_ups_restores_context_but_claimed_cancel_does_not(self):
        with state_store._transaction(self.db) as db:
            db.execute('UPDATE auto_run_sessions SET resume_context_pending=1')
        first=self.reserve()
        with state_store._transaction(self.db) as db:
            auto_run._cancel_request(db,db.execute('SELECT * FROM auto_run_execution_requests').fetchone(),'Launch failed')
        self.assertEqual(self.row('auto_run_sessions')['resume_context_pending'],1)
        second=self.reserve()
        packet=auto_run.claim_request(self.db,second,self.wi,'thread','turn',str(self.root))
        self.assertEqual(packet['is_resume'],1)
        with state_store._transaction(self.db) as db:
            auto_run._cancel_request(db,db.execute('SELECT * FROM auto_run_execution_requests WHERE id=?',(second,)).fetchone(),'After UPS')
        self.assertEqual(self.row('auto_run_sessions')['resume_context_pending'],0)
        self.assertEqual(self.row('auto_run_execution_requests','WHERE id=?',(first,))['is_resume'],1)

    def test_ups_adds_context_only_to_verified_resume_and_preserves_final_check_rules(self):
        for resumed in (False,True):
            packet={'id':'request','session_id':self.session,'work_item_id':self.wi,'kind':'final_check','is_resume':resumed}
            with patch.dict('os.environ',{auto_run.REQUEST_ENV:'request'}),patch.object(auto_run,'claim_request',return_value=packet):
                output=user_prompt_submit.dispatch_user_prompt_submit({'prompt':f'a/ {self.wi}','session_id':'thread','turn_id':'turn','cwd':str(self.root)},database_path=self.db)
            context=output['hookSpecificOutput']['additionalContext']
            self.assertEqual('사용자가 같은 Codex 대화에서 수동 작업' in context,resumed)
            if resumed:self.assertIn('검토만',context)

    def test_manual_command_quotes_path_and_never_uses_next_wi_conversation(self):
        self.pause()
        url=f'/api/auto-run/sessions/{self.session}'
        self.assertIsNone(self.client.get(url).json()['manual_conversation'])
        path=str(self.root/"folder ' ; echo nope")
        with state_store._transaction(self.db) as db:
            db.execute('UPDATE auto_run_sessions SET worktree_path=?',(path,))
            db.execute('UPDATE auto_run_session_items SET codex_thread_id=?',('thread-123',))
        manual=self.client.get(url).json()['manual_conversation']
        self.assertEqual(shlex.split(manual['command']),['env','-u',auto_run.REQUEST_ENV,'codex','--no-daemon','resume','thread-123','-C',path])
        with state_store._transaction(self.db) as db:
            db.execute("UPDATE auto_run_sessions SET status='cancelled'")
        detail=self.client.get(url).json()
        self.assertIsNone(detail['resume_kind'])
        self.assertEqual(detail['manual_conversation']['thread_id'],'thread-123')

    def test_final_check_reserved_by_console_also_receives_resume_context(self):
        request=self.reserve('final_check')
        auto_run.claim_request(self.db,request,self.wi,'thread','turn',str(self.root))
        run=state_store.start_run(self.wi,intent='Review',recall_query='review',actor='test',auto_run_request_id=request,database_path=self.db)
        with state_store._transaction(self.db) as db:
            db.execute("UPDATE auto_run_execution_requests SET codex_pid=123,codex_process_started_at='old'")
            auto_run._cancel_request(db,db.execute('SELECT * FROM auto_run_execution_requests').fetchone(),'Stopped')
            auto_run._pause_session(db,self.session,'Stopped')
        with patch.object(auto_run,'_process_status',return_value='exited'):
            auto_run.queue_resume(self.db,self.session,final_run_id=run['id'])
        latest=self.row('auto_run_execution_requests','ORDER BY rowid DESC LIMIT 1')
        self.assertEqual((latest['kind'],latest['is_resume'],latest['run_id']),('final_check',1,None))
        self.assertEqual(self.row('auto_run_sessions')['resume_context_pending'],0)

    def test_v3_migration_preserves_existing_rows_and_matches_fresh_schema(self):
        old=sqlite3.connect(':memory:')
        self.addCleanup(old.close)
        old.executescript(schema_history.BASELINE.read_text())
        for step in schema_history.MANIFEST['migrations']:
            if step['to']<=3:old.executescript((schema_history.DIRECTORY/step['file']).read_text())
        old.execute("INSERT INTO auto_run_sessions(id,status,worktree_path,created_at,updated_at) VALUES('old','paused','/tmp','before','before')")
        old.commit()
        old.executescript((schema_history.DIRECTORY/'migrations/003-to-004.sql').read_text())
        self.assertEqual(old.execute('SELECT id,status,resume_context_pending FROM auto_run_sessions').fetchone(),('old','paused',0))
        self.assertEqual(schema_history.fingerprint(old)['sha256'],schema_history.MANIFEST['migrations'][-1]['sha256'])
        self.assertEqual(old.execute('PRAGMA integrity_check').fetchone()[0],'ok')
        self.assertEqual(old.execute('PRAGMA foreign_key_check').fetchall(),[])


class ReapprovedFilesTests(unittest.TestCase):
    def test_changed_tree_gets_new_review_but_same_tree_reuses_existing_approval(self):
        # Git runs outside the SQLite transaction; only the reservation is atomic.
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);db=root/'state.db';state_store.initialize_database(db)
            wi=state_store.create_ready_work_item(title='Review',kind='verification',goal='Review edits',next_action='Review',acceptance_criteria=['Done'],actor='test',database_path=db)['id']
            session=auto_run.create_session(db,wi,'model',root)
            with state_store._transaction(db) as connection:
                connection.execute('UPDATE auto_run_sessions SET resume_context_pending=1')
            item={'session_id':session,'work_item_id':wi,'worktree_path':str(root),'base_head':'base','branch_name':None}
            previous={'review_tree':'reviewed'}
            with patch.object(auto_run,'_completion_context',return_value=(item,previous)),patch.object(auto_run,'_check_branch'),patch.object(auto_run,'_worktree_snapshot',return_value='reviewed'):
                self.assertEqual(auto_run._recheck_resumed_approval(db,session,wi),(None,True))
            with patch.object(auto_run,'_completion_context',return_value=(item,previous)),patch.object(auto_run,'_check_branch'),patch.object(auto_run,'_worktree_snapshot',return_value='changed'),patch.object(auto_run,'_git',return_value='base'):
                request,approved=auto_run._recheck_resumed_approval(db,session,wi)
            self.assertFalse(approved)
            with state_store.open_database(db) as connection:
                row=connection.execute('SELECT kind,is_resume,run_id FROM auto_run_execution_requests WHERE id=?',(request,)).fetchone()
                self.assertEqual(tuple(row),('final_check',1,None))
            with patch.object(auto_run,'_completion_context',return_value=(item,previous)),patch.object(auto_run,'_check_branch'),patch.object(auto_run,'_worktree_snapshot',return_value='changed'),patch.object(auto_run,'_git',return_value='manual-commit'):
                with self.assertRaisesRegex(state_store.ConflictError,'수동 커밋'):
                    auto_run._recheck_resumed_approval(db,session,wi)

    def test_real_git_changed_approved_files_are_reviewed_again_before_completion(self):
        import subprocess
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            def git(*args):
                return subprocess.check_output(['git','-C',str(root),*args],text=True).strip()
            git('init','-q');git('config','user.name','Fixture');git('config','user.email','fixture@example.invalid')
            (root/'result.txt').write_text('baseline')
            git('add','result.txt');git('commit','-qm','Baseline')
            base=git('rev-parse','HEAD')
            db=root/'test-state.db'
            # Keep test DB outside the worktree snapshot.
            git('config','core.excludesfile',str(root/'.git'/'fixture-ignore'))
            (root/'.git'/'fixture-ignore').write_text('test-state.db*\n')
            state_store.initialize_database(db)
            wi=state_store.create_ready_work_item(title='Review',kind='verification',goal='Recheck edits',next_action='Review',acceptance_criteria=['Reviewed'],actor='test',database_path=db)['id']
            session=auto_run.create_session(db,wi,'model',root)
            with state_store._transaction(db) as connection:
                connection.execute("UPDATE auto_run_session_items SET status='running',base_head=?",(base,))
                criterion=connection.execute('SELECT id FROM acceptance_criteria').fetchone()[0]
            state_store.waive_criterion(criterion,actor='test',reason='Isolated state-machine fixture',database_path=db)
            (root/'result.txt').write_text('first version')
            with state_store._transaction(db) as connection:
                item=auto_run._owned_ready_item(connection,session,wi)
                request=auto_run._register_request(connection,item,'final_check')
                connection.execute('UPDATE auto_run_execution_requests SET review_tree=? WHERE id=?',(auto_run._worktree_snapshot(str(root)),request))
            auto_run.claim_request(db,request,wi,'thread','old-turn',str(root))
            old=state_store.start_run(wi,intent='Review',recall_query='review',actor='test',auto_run_request_id=request,database_path=db)
            state_store.finish_run(old['id'],run_status='succeeded',work_item_status='ready',summary='Approved',reason='Fixture',actor='test',next_action='Complete',final_check_approved=True,database_path=db)
            with state_store._transaction(db) as connection:
                connection.execute("UPDATE auto_run_execution_requests SET status='closed' WHERE id=?",(request,))
                auto_run._pause_session(connection,session,'Closeout interrupted')
            auto_run.queue_resume(db,session)
            auto_run._claim_queued_session(db,session)
            self.assertEqual(auto_run._queued_continuation(db,session),(None,True))
            (root/'result.txt').write_text('manual fix')
            fresh,approved=auto_run._recheck_resumed_approval(db,session,wi)
            self.assertFalse(approved)
            packet=auto_run.claim_request(db,fresh,wi,'thread','new-turn',str(root))
            self.assertEqual(packet['is_resume'],1)
            review=state_store.start_run(wi,intent='Review manual fix',recall_query='manual review',actor='test',auto_run_request_id=fresh,database_path=db)
            with state_store._transaction(db) as connection:
                self.assertEqual(connection.execute('SELECT final_check_run_id FROM auto_run_session_items').fetchone()[0],review['id'])
                self.assertEqual(connection.execute('SELECT status FROM work_items').fetchone()[0],'in_progress')
                connection.execute('UPDATE auto_run_execution_requests SET review_tree=? WHERE id=?',(auto_run._worktree_snapshot(str(root)),fresh))
            state_store.finish_run(review['id'],run_status='succeeded',work_item_status='ready',summary='Approved new files',reason='Fixture',actor='test',next_action='Complete',final_check_approved=True,database_path=db)
            with state_store._transaction(db) as connection:
                connection.execute("UPDATE auto_run_execution_requests SET status='closed' WHERE id=?",(fresh,))
            self.assertIsNone(auto_run._complete_item(db,session,wi))
            self.assertEqual(git('show','HEAD:result.txt'),'manual fix')
            with state_store._transaction(db) as connection:
                self.assertEqual(connection.execute('SELECT status FROM work_items').fetchone()[0],'done')
                self.assertEqual(connection.execute('SELECT count(*) FROM runs WHERE status=\'succeeded\'').fetchone()[0],2)
                self.assertEqual(connection.execute('SELECT resume_context_pending FROM auto_run_sessions').fetchone()[0],0)
