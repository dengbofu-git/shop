"""Real two-connection race against the import admission boundary, synthetic data."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import skipUnless
from unittest.mock import patch
import uuid

from django.db import connection, connections, IntegrityError, OperationalError
from django.test import TransactionTestCase
from django.utils import timezone
from support_ai.models import SupportConversation, SupportTask, SupportTurn
from ai_storage.database import alias
from users.models import UserProfile
from tools import database_transfer as transfer


@skipUnless(alias() == 'default' and connection.vendor == 'postgresql', 'requires unified PostgreSQL')
class TransferWriteRaceTests(TransactionTestCase):
    def test_baseline_check_excludes_a_racing_target_writer(self):
        self.assertTrue(connection.settings_dict['NAME'].startswith('test_'))
        UserProfile.objects.create(username='guardseed', is_active=True)
        models=transfer.model_tables();tables=[]
        with TemporaryDirectory() as folder:
            folder=Path(folder)
            for name,model in models.items():
                table={'table':name,'columns':transfer.describe(model),'dependencies':sorted({
                    f.remote_field.model._meta.db_table for f in model._meta.local_fields
                    if f.is_relation and f.remote_field.model is not model})}
                rows=transfer.read_rows(connection,table)
                data=b''.join(transfer.encoded(row)+b'\n' for row in rows)
                (folder/(name+'.jsonl')).write_bytes(data)
                table.update(rows=len(rows),file_sha256=hashlib.sha256(data).hexdigest(),content_sha256=transfer.content_digest(rows))
                tables.append(table)
            (folder/'manifest.json').write_bytes(transfer.encoded({'format':1,'complete':True,'tables':tables}))
            baseline=transfer.snapshot(connection,tables);token=str(uuid.uuid4())
            with connection.cursor() as cursor:
                cursor.execute('CREATE SCHEMA tea_saas_transfer')
                cursor.execute('CREATE TABLE tea_saas_transfer.receipt (id integer PRIMARY KEY, token uuid, state text, baseline jsonb, archive_sha256 text)')
                cursor.execute('INSERT INTO tea_saas_transfer.receipt VALUES (1,%s,%s,%s,NULL)',[token,'prepared',json.dumps(baseline)])
            self.addCleanup(self.drop_test_receipt)
            def writer():
                connections.close_all()
                try:
                    with connections['default'].cursor() as cursor:cursor.execute("SET lock_timeout = '150ms'")
                    UserProfile.objects.create(username='guardrace',is_active=True)
                    return 'committed'
                except OperationalError as error:
                    return error.__cause__.pgcode
                finally:connections.close_all()
            original=transfer.snapshot;writer_result=[]
            def observe_baseline(conn,items):
                result=original(conn,items)
                if not writer_result:
                    with ThreadPoolExecutor(max_workers=1) as pool:
                        writer_result.append(pool.submit(writer).result(timeout=5))
                return result
            with patch.object(transfer,'target_connection',return_value=connection),patch.object(transfer,'snapshot',side_effect=observe_baseline):
                self.assertEqual(transfer.import_archive(folder,token)['state'],'applied')
            self.assertEqual(writer_result,['55P03'])
            self.assertTrue(UserProfile.objects.filter(username='guardseed').exists())
            self.assertFalse(UserProfile.objects.filter(username='guardrace').exists())

    @staticmethod
    def drop_test_receipt():
        with connection.cursor() as cursor:cursor.execute('DROP SCHEMA IF EXISTS tea_saas_transfer CASCADE')


@skipUnless(alias() == 'default' and connection.vendor == 'postgresql', 'requires unified PostgreSQL')
class TransferTaskCycleTests(TransactionTestCase):
    """Offline synthetic focus/task archives retain transactional admission."""

    def setUp(self):
        self.assertTrue(connection.settings_dict['NAME'].startswith('test_'))
        user = UserProfile.objects.create(username='taskseed', is_active=True)
        self.conversation = SupportConversation.objects.create(user=user, revision=1)
        self.turn = SupportTurn.objects.create(
            conversation=self.conversation, user=user, request_id=uuid.uuid4(),
            request_hash='a'*64, sequence=1, user_text='推荐绿茶', answer='合成推荐',
            intent='recommendation', response={'synthetic': True})
        self.task = SupportTask.objects.create(
            conversation=self.conversation, title='合成绿茶推荐',
            state={'synthetic': True, 'category': '绿茶', 'budget': '300.00'},
            expires_at=timezone.now()+timedelta(hours=24),
            source_turn=self.turn, last_changed_turn=self.turn)
        self.conversation.active_task = self.task
        self.conversation.save(update_fields=['active_task'])

    @staticmethod
    def write_table(folder, table, rows):
        data = b''.join(transfer.encoded(row)+b'\n' for row in rows)
        (folder/(table['table']+'.jsonl')).write_bytes(data)
        table.update(rows=len(rows), file_sha256=hashlib.sha256(data).hexdigest(),
                     content_sha256=transfer.content_digest(rows))

    def export_archive(self, folder):
        tables = []
        for name,model in transfer.model_tables().items():
            table = {'table':name, 'columns':transfer.describe(model),
                     'dependencies':transfer.model_dependencies(model)}
            self.write_table(folder, table, transfer.read_rows(connection, table))
            tables.append(table)
        manifest = {'format':1, 'complete':True, 'tables':tables}
        self.write_manifest(folder, manifest)
        return manifest

    @staticmethod
    def write_manifest(folder, manifest):
        (folder/'manifest.json').write_bytes(transfer.encoded(manifest))

    def prepare_receipt(self, tables):
        baseline = transfer.snapshot(connection, tables)
        token = str(uuid.uuid4())
        with connection.cursor() as cursor:
            cursor.execute('CREATE SCHEMA tea_saas_transfer')
            cursor.execute('CREATE TABLE tea_saas_transfer.receipt (id integer PRIMARY KEY, token uuid, '
                           'state text, baseline jsonb, archive_sha256 text)')
            cursor.execute('INSERT INTO tea_saas_transfer.receipt VALUES (1,%s,%s,%s,NULL)',
                           [token, 'prepared', json.dumps(baseline)])
        self.addCleanup(TransferWriteRaceTests.drop_test_receipt)
        return token, baseline

    @staticmethod
    def receipt_state():
        with connection.cursor() as cursor:
            cursor.execute('SELECT state,archive_sha256 FROM tea_saas_transfer.receipt WHERE id=1')
            return cursor.fetchone()

    @staticmethod
    def trigger_states():
        with connection.cursor() as cursor:
            cursor.execute("SELECT tgrelid::regclass::text,tgname,tgenabled FROM pg_trigger "
                           "WHERE tgrelid IN ('support_ai_supportconversation'::regclass,"
                           "'support_ai_supporttask'::regclass,'ai_storage_knowledgechunk'::regclass,"
                           "'ai_storage_knowledgedocument'::regclass,'ai_storage_embeddingspace'::regclass) "
                           "ORDER BY 1,2")
            return cursor.fetchall()

    def test_nonempty_focus_task_and_turn_archive_roundtrip_restores_exact_content(self):
        with TemporaryDirectory() as folder:
            folder = Path(folder)
            manifest = self.export_archive(folder)
            # A different prepared target proves the archived focus is restored,
            # rather than accidentally retained from the target baseline.
            SupportConversation.objects.filter(pk=self.conversation.pk).update(active_task=None)
            SupportTask.objects.filter(pk=self.task.pk).update(title='target baseline')
            token, _ = self.prepare_receipt(manifest['tables'])
            triggers = self.trigger_states()
            with patch.object(transfer, 'target_connection', return_value=connection):
                result = transfer.import_archive(folder, token)
                self.assertTrue(transfer.verify_target(folder)['content_equal'])
                with self.assertRaisesRegex(transfer.TransferError, 'receipt'):
                    transfer.import_archive(folder, token)
            self.assertEqual(result['state'], 'applied')
            self.conversation.refresh_from_db()
            self.task.refresh_from_db()
            self.assertEqual(self.conversation.active_task_id, self.task.pk)
            self.assertEqual(self.task.conversation_id, self.conversation.pk)
            self.assertEqual(self.task.source_turn_id, self.turn.pk)
            self.assertEqual(self.task.last_changed_turn_id, self.turn.pk)
            self.assertEqual(self.task.title, '合成绿茶推荐')
            self.assertEqual(self.task.state['budget'], '300.00')
            self.assertEqual(self.trigger_states(), triggers)

    def test_dangling_focus_rejects_and_rolls_back_all_content_receipt_and_triggers(self):
        with TemporaryDirectory() as folder:
            folder = Path(folder)
            manifest = self.export_archive(folder)
            table = next(t for t in manifest['tables'] if t['table']=='support_ai_supportconversation')
            rows = transfer.read_rows(connection, table)
            focus_index = [c['name'] for c in table['columns']].index('active_task_id')
            rows[0][focus_index] = str(uuid.uuid4())
            self.write_table(folder, table, rows)
            self.write_manifest(folder, manifest)
            # Integrity hashes are valid; rejection must come from live FK checks.
            transfer.validate_archive(folder)
            token, baseline = self.prepare_receipt(manifest['tables'])
            triggers = self.trigger_states()
            with patch.object(transfer, 'target_connection', return_value=connection):
                with self.assertRaises(IntegrityError):
                    transfer.import_archive(folder, token)
            self.assertEqual(transfer.snapshot(connection, manifest['tables']), baseline)
            self.assertEqual(self.receipt_state(), ('prepared', None))
            self.assertEqual(self.trigger_states(), triggers)
            self.conversation.refresh_from_db()
            self.assertEqual(self.conversation.active_task_id, self.task.pk)

    def test_archive_cannot_hide_dependencies_to_bypass_cycle_admission(self):
        with TemporaryDirectory() as folder:
            folder = Path(folder)
            manifest = self.export_archive(folder)
            token, baseline = self.prepare_receipt(manifest['tables'])
            table = next(t for t in manifest['tables'] if t['table']=='support_ai_supportconversation')
            table['dependencies'] = []
            self.write_manifest(folder, manifest)
            with patch.object(transfer, 'target_connection', return_value=connection):
                with self.assertRaisesRegex(transfer.TransferError, 'dependency contract'):
                    transfer.import_archive(folder, token)
            self.assertEqual(transfer.snapshot(connection, manifest['tables']), baseline)
            self.assertEqual(self.receipt_state(), ('prepared', None))
