"""Cutover admission and recovery; destructive tests require disposable PG/Redis."""
import copy
import io
import json
import os
import tempfile
import uuid
from datetime import timedelta
from pathlib import Path
from unittest import skipUnless
from unittest.mock import Mock, patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connections
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.utils import timezone
from redis import Redis

from tools.postgresql_identity import database_identity
from . import history_reset as reset
from .models import SupportConversation, SupportTurn
from .order_page import key as page_key


def proof_for(plan):
    return {'schema': reset.PLAN_SCHEMA, 'plan_id': plan['plan_id'],
            'plan_fingerprint': reset.fingerprint(plan), 'target': plan['target'],
            'verified_at': reset.utc_now(), **dict.fromkeys(reset.PROOF_FLAGS, True),
            'evidence': {source: 'isolated fixture evidence: ' + source for source in reset.PROOF_SOURCES}}


class HistoryResetAdmissionTests(SimpleTestCase):
    def make_plan(self):
        return {'schema': reset.PLAN_SCHEMA, 'plan_id': str(uuid.uuid4()),
                'target': {'postgres': {'database': 'fixture', 'system_identifier': '123'},
                           'redis': {'run_id': 'a' * 40, 'db': 9}},
                'created_at': reset.utc_now(), 'conversations': [], 'redis_keys': []}

    def test_plan_signature_rejects_scope_tampering_and_preview_cannot_overwrite(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'plan.json'
            plan = self.make_plan()
            reset.write_signed(path, plan, create=True)
            self.assertEqual(reset.read_signed(path), plan)
            with self.assertRaises(FileExistsError):
                reset.write_signed(path, self.make_plan(), create=True)
            envelope = json.loads(path.read_text())
            envelope['data']['redis_keys'].append({'key': 'cart-add-receipt:synthetic'})
            path.write_text(json.dumps(envelope))
            with self.assertRaises(reset.ResetRefused):
                reset.read_signed(path)

    def test_drain_proof_requires_every_writer_not_just_zero_mcp_sessions(self):
        plan = self.make_plan()
        valid = proof_for(plan)
        reset.require_drain_proof(valid, plan)
        for flag in reset.PROOF_FLAGS:
            incomplete = copy.deepcopy(valid)
            incomplete.pop(flag)
            incomplete['active_sessions'] = 0
            with self.subTest(flag=flag), self.assertRaises(reset.ResetRefused):
                reset.require_drain_proof(incomplete, plan)
        for field, value in [('plan_id', str(uuid.uuid4())), ('plan_fingerprint', 'f' * 64),
                             ('target', {}), ('evidence', {}), ('verified_at', '2020-01-01T00:00:00+00:00')]:
            invalid = dict(valid, **{field: value})
            with self.subTest(field=field), self.assertRaises(reset.ResetRefused):
                reset.require_drain_proof(invalid, plan)

    def test_first_apply_refuses_new_session_and_late_committed_turns(self):
        frozen = [{'id': str(uuid.uuid4()), 'revision': 1, 'turn_count': 1, 'binding': 'a'}]
        added = {'id': str(uuid.uuid4()), 'revision': 0, 'turn_count': 0, 'binding': 'b'}
        for current in [frozen + [added], [], [dict(frozen[0], turn_count=2, binding='changed')]]:
            with self.subTest(current=current), self.assertRaises(reset.ResetRefused):
                reset.require_frozen_conversations(current, frozen, resume=False)
        reset.require_frozen_conversations(frozen + [added], frozen, resume=True)
        reset.require_frozen_conversations([], frozen, resume=True)
        with self.assertRaises(reset.ResetRefused):
            reset.require_frozen_conversations([dict(frozen[0], revision=2)], frozen, resume=True)

    def test_cache_expiry_is_safe_new_or_replaced_binding_is_not(self):
        frozen = [{'key': reset.PREFIX + 'a' * 40, 'sha256': 'a', 'redis_sha1': 'a'}]
        new = {'key': reset.PREFIX + 'b' * 40, 'sha256': 'b', 'redis_sha1': 'b'}
        reset.require_frozen_keys([], frozen, resume=False)
        with self.assertRaises(reset.ResetRefused):
            reset.require_frozen_keys(frozen + [new], frozen, resume=False)
        reset.require_frozen_keys(frozen + [new], frozen, resume=True)
        with self.assertRaises(reset.ResetRefused):
            reset.require_frozen_keys([dict(frozen[0], sha256='changed')], frozen, resume=True)

    def test_redis_default_identity_checks_actual_db_against_configuration(self):
        client = Mock()
        client.info.return_value = {'run_id': 'a' * 40}
        client.client_info.return_value = {'db': 9}
        client.connection_pool.connection_kwargs = {'db': 9}
        self.assertEqual(reset.redis_identity(client), {'alias': 'default', 'run_id': 'a' * 40, 'db': 9})
        client.client_info.return_value = {'db': '9'}
        self.assertEqual(reset.redis_identity(client)['db'], 9)
        client.connection_pool.connection_kwargs = {'db': 0}
        with self.assertRaises(reset.ResetRefused):
            reset.redis_identity(client)

    @override_settings(AI_STORAGE_DB_ALIAS='default')
    def test_both_postgres_and_redis_expectations_are_mandatory(self):
        client = Mock()
        with patch.object(reset, 'require_database_identity', return_value=('fixture', '123')) as pg:
            with patch.object(reset, 'redis_identity', return_value={'alias': 'default', 'run_id': 'a' * 40, 'db': 9}):
                target, _ = reset.require_targets('fixture', '123', 'a' * 40, 9, client=client)
                pg.assert_called_once_with(connections['default'], 'fixture', '123')
                self.assertEqual(target['postgres']['system_identifier'], '123')
                for run_id, db in [('', 9), ('a' * 40, None), ('a' * 40, 0)]:
                    with self.subTest(run_id=run_id, db=db), self.assertRaises(reset.ResetRefused):
                        reset.require_targets('fixture', '123', run_id, db, client=client)

    def test_invalid_mapping_never_becomes_a_broad_prefix_deletion(self):
        client = Mock()
        client.scan_iter.return_value = [reset.PREFIX + 'a' * 40]
        client.get.return_value = json.dumps({'owner': 1, 'conversation': str(uuid.uuid4()),
                                            'revision': 1, 'ids': ['synthetic-order']})
        with self.assertRaises(reset.ResetRefused):
            reset.redis_snapshot(client)
        client.eval.assert_not_called()

    def test_command_apply_requires_plan_confirmation_and_proof_before_connecting(self):
        with patch.object(reset, 'require_targets') as admission:
            with self.assertRaises(CommandError):
                call_command('reset_support_history', '--apply', '--plan', 'synthetic-plan.json',
                             '--expected-database-name', 'fixture', '--expected-system-identifier', '123',
                             '--expected-redis-run-id', 'a' * 40, '--expected-redis-db', '9', stdout=io.StringIO())
            admission.assert_not_called()


@skipUnless(os.getenv('TEA_SAAS_PG_TEST_PORT') and os.getenv('CART_TEST_REDIS_URL'),
            'Requires the root-runner disposable PostgreSQL and Redis fixtures')
@override_settings(AI_STORAGE_DB_ALIAS='default')
class HistoryResetPostgresTests(TransactionTestCase):
    databases = {'default'}

    def setUp(self):
        if connections['default'].vendor != 'postgresql':
            self.skipTest('PostgreSQL table/advisory locking is part of the cutover contract')
        from users.models import UserProfile
        self.user = UserProfile.objects.create(username='resetbuyer', is_active=True)
        self.conversation = SupportConversation.objects.create(user=self.user, revision=1)
        self.turn(self.conversation, 1)
        self.client = Redis.from_url(os.environ['CART_TEST_REDIS_URL'])
        self.addCleanup(self.client.close)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'plan.json'
        database, system_id = database_identity(connections['default'])
        redis = reset.redis_identity(self.client)
        self.target, _ = reset.require_targets(database, system_id, redis['run_id'], redis['db'], client=self.client)
        self.mapping(self.conversation)

    def turn(self, conversation, sequence):
        return SupportTurn.objects.create(user=self.user, conversation=conversation, request_id=uuid.uuid4(),
                                          request_hash='fixture-hash', sequence=sequence,
                                          user_text='synthetic private text', answer='synthetic private answer',
                                          intent='knowledge', response={'answer': 'synthetic private answer'})

    def mapping(self, conversation):
        name = page_key(self.user.pk, conversation.pk)
        self.client.set(name, json.dumps({'owner': self.user.pk, 'conversation': str(conversation.pk),
                                         'revision': 1, 'ids': ['SYNTHETIC-PRIVATE-ORDER']}), ex=86400)
        self.addCleanup(self.client.delete, name)
        return name

    def freeze(self):
        return reset.preview(self.target, self.client, self.path)

    def apply(self, plan):
        return reset.apply(self.path, self.target, self.client, proof_for(plan), reset.confirmation(plan))

    def test_only_frozen_assistant_rows_and_owned_cache_are_removed(self):
        from ai_storage.models import BuyerMemory, KnowledgeDocument
        from django.contrib.sessions.models import Session
        from engagement.models import Conversation, Message
        from orders.models import OrderInfo
        from users.models import UserProfile
        from .models import SupportPreference, AgentConfiguration
        BuyerMemory.objects.create(owner_id=self.user.pk, preferences={'synthetic': True})
        SupportPreference.objects.create(user=self.user, preferences={'synthetic': True})
        AgentConfiguration.objects.create(pk=1)
        KnowledgeDocument.objects.create(source_key='history-reset-fixture', title='Synthetic', owner_id=self.user.pk)
        merchant = UserProfile.objects.create(username='resetmerch')
        human = Conversation.objects.create(buyer=self.user, merchant=merchant)
        Message.objects.create(conversation=human, sender=self.user, text='synthetic human message',
                               request_id='fixture', fingerprint='fixture')
        OrderInfo.objects.create(order_id='SYNTHETIC-PRIVATE-ORDER', user_profile=self.user,
                                 total_amount=10, total_count=1, freight=0, status=1,
                                 receiver='Synthetic', address='Synthetic', receiver_mobile='000', tag='Test')
        Session.objects.create(session_key='history-reset-synthetic-session', session_data='synthetic',
                               expire_date=timezone.now() + timedelta(days=1))
        preserved = {'cart-add-receipt:history-reset-synthetic:fixture': 'receipt',
                     'carts_history-reset-synthetic': 'cart', 'login:history-reset-synthetic': 'login',
                     'support-order-page-other:fixture': 'unowned prefix'}
        for name, value in preserved.items():
            self.client.set(name, value)
            self.addCleanup(self.client.delete, name)
        before = reset.protected_counts()
        plan = self.freeze()
        serialized = self.path.read_text()
        self.assertNotIn('synthetic private', serialized)
        self.assertNotIn('SYNTHETIC-PRIVATE-ORDER', serialized)
        result = self.apply(plan)
        self.assertEqual(result['status'], 'complete')
        self.assertFalse(SupportConversation.objects.exists())
        self.assertFalse(SupportTurn.objects.exists())
        self.assertEqual(reset.protected_counts(), before)
        for name, value in preserved.items():
            self.assertEqual(self.client.get(name).decode(), value)

    def test_existing_recommendation_task_keeps_the_old_cutover_from_deleting_history(self):
        from .models import SupportTask

        task = SupportTask.objects.create(
            conversation=self.conversation, title='synthetic task',
            expires_at=timezone.now() + timedelta(days=1),
        )
        plan = self.freeze()
        with self.assertRaisesRegex(reset.ResetRefused, 'protected model'):
            self.apply(plan)
        self.assertTrue(SupportTask.objects.filter(pk=task.pk).exists())
        self.assertTrue(SupportConversation.objects.filter(pk=self.conversation.pk).exists())
        self.assertTrue(SupportTurn.objects.filter(conversation=self.conversation).exists())

    def test_new_session_or_inflight_commit_after_preview_aborts_before_deletion(self):
        plan = self.freeze()
        added = SupportConversation.objects.create(user=self.user)
        with self.assertRaises(reset.ResetRefused):
            self.apply(plan)
        self.assertEqual(SupportConversation.objects.count(), 2)
        added.delete()
        self.turn(self.conversation, 2)
        with self.assertRaises(reset.ResetRefused):
            self.apply(plan)
        self.assertEqual(SupportTurn.objects.count(), 2)
        self.assertFalse(Path(str(self.path) + '.progress.json').exists())

    def test_redis_failure_resumes_same_freeze_and_preserves_new_session(self):
        plan = self.freeze()
        with patch.object(self.client, 'eval', side_effect=ConnectionError('synthetic interrupted cleanup')):
            with self.assertRaises(ConnectionError):
                self.apply(plan)
        self.assertFalse(SupportConversation.objects.exists())
        self.assertEqual(reset.read_signed(str(self.path) + '.progress.json')['status'], 'database_deleted')
        new = SupportConversation.objects.create(user=self.user)
        self.turn(new, 1)
        new_key = self.mapping(new)
        result = self.apply(plan)
        self.assertEqual(result['status'], 'complete')
        self.assertTrue(SupportConversation.objects.filter(pk=new.pk).exists())
        self.assertTrue(self.client.exists(new_key))
        # Reusing a completed plan is a receipt check, never another all-history reset.
        self.assertEqual(self.apply(plan)['status'], 'complete')
        self.assertTrue(SupportConversation.objects.filter(pk=new.pk).exists())
        self.mapping(self.conversation)
        with self.assertRaises(reset.ResetRefused):
            self.apply(plan)
        self.assertTrue(SupportConversation.objects.filter(pk=new.pk).exists())

    def test_late_new_session_after_database_commit_invalidates_drain_proof(self):
        plan = self.freeze()
        evaluate = self.client.eval
        created = []

        def late_writer(*args):
            new = SupportConversation.objects.create(user=self.user)
            self.turn(new, 1)
            self.mapping(new)
            created.append(new.pk)
            return evaluate(*args)

        with patch.object(self.client, 'eval', side_effect=late_writer):
            with self.assertRaises(reset.ResetRefused):
                self.apply(plan)
        self.assertTrue(SupportConversation.objects.filter(pk=created[0]).exists())
        self.assertEqual(reset.read_signed(str(self.path) + '.progress.json')['status'], 'database_deleted')
        # Once the external writer is actually stopped, recovery still deletes
        # only the original frozen UUID set, never this newly committed session.
        self.assertEqual(self.apply(plan)['status'], 'complete')
        self.assertTrue(SupportConversation.objects.filter(pk=created[0]).exists())

    def test_atomic_redis_fingerprint_check_does_not_delete_replaced_or_other_keys(self):
        plan = self.freeze()
        name = page_key(self.user.pk, self.conversation.pk)
        self.client.set(name, 'replacement from a late producer')
        with self.assertRaises(reset.ResetRefused):
            self.apply(plan)
        self.assertTrue(SupportConversation.objects.exists())
        self.assertEqual(self.client.get(name), b'replacement from a late producer')
        # Lua must also recheck immediately before deleting, closing the read/DEL gap.
        self.assertEqual(self.client.eval(reset.DELETE_KEYS, 1, name, plan['redis_keys'][0]['redis_sha1']), -1)
        self.assertTrue(self.client.exists(name))
