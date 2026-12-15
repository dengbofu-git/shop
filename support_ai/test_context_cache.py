"""Recent context cache regressions against committed PostgreSQL/SQLite rows."""

import json
import os
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock, patch
from uuid import uuid4

from django.db import connection, transaction
from django.test import TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from redis.exceptions import ConnectionError as RedisConnectionError

from users.models import UserProfile

from . import context_cache
from .context import ConversationConflict, commit_turn, recent_context
from .mcp_client import AgentDataAccess, McpServiceError
from .mcp_testing import SyntheticMcpTransport, config
from .models import SupportConversation, SupportTurn
from .semantic_planning import DialogueState, active_state


class MemoryRedis:
    """Minimal Redis protocol substitute for tests without a disposable server."""

    def __init__(self):
        self.entries = {}

    def get(self, key):
        return self.entries.get(key, (None, None))[0]

    def set(self, key, value, *, pxat):
        self.entries[key] = (value, pxat)
        return True

    def pttl(self, key):
        _, deadline = self.entries.get(key, (None, None))
        if deadline is None:
            return -2
        return deadline - int(datetime.now(UTC).timestamp() * 1000)

    def delete(self, *keys):
        for key in keys:
            self.entries.pop(key, None)


@override_settings(SUPPORT_MCP_TRANSPORT='stdio')
class RecentContextCacheTests(TransactionTestCase):
    def setUp(self):
        self.buyer = UserProfile.objects.create(username='ctx-buyer', user_type='customer', is_active=True)
        self.other = UserProfile.objects.create(username='ctx-other', user_type='customer', is_active=True)
        url = os.environ.get('CONTEXT_TEST_REDIS_URL')
        if url:
            self.enterContext(override_settings(CACHES={
                'default': {'BACKEND': 'django_redis.cache.RedisCache', 'LOCATION': url},
            }))
            self.raw_redis = context_cache.connection()
            self.raw_redis.ping()
        else:
            self.raw_redis = MemoryRedis()
        self.redis = Mock(wraps=self.raw_redis)
        self.written_keys = set()
        self.redis.set.side_effect = self.track_write
        self.addCleanup(self.delete_written_keys)
        self.enterContext(patch.object(context_cache, 'connection', return_value=self.redis))
        self.enterContext(patch('support_ai.mcp_client.StdioMcpTransport', SyntheticMcpTransport))

    def track_write(self, key, *args, **kwargs):
        self.written_keys.add(key)
        return self.raw_redis.set(key, *args, **kwargs)

    def delete_written_keys(self):
        if self.written_keys:
            self.raw_redis.delete(*self.written_keys)

    def commit(self, conversation=None, *, buyer=None, text='推荐红茶', response=None):
        buyer = buyer or self.buyer
        saved = commit_turn(buyer, conversation, conversation.revision if conversation else 0,
                            uuid4(), 'cache-fixture', text,
                            {'answer': '合成回复', 'intent': 'recommendation', **(response or {})})
        return SupportConversation.objects.get(pk=saved['conversation_id'])

    def cache_key(self, conversation):
        return context_cache.key(conversation.user_id, conversation.pk, conversation.revision)

    def assert_no_turn_query(self, queries):
        table = SupportTurn._meta.db_table.lower()
        self.assertFalse(any(table in query['sql'].lower() for query in queries), queries.captured_queries)

    def access(self, conversation=None, *, buyer=None, preview_history=None):
        return AgentDataAccess(config=config(), message='继续', owner_id=(buyer or self.buyer).pk,
                               conversation=conversation, preview_history=preview_history)

    def test_committed_projection_and_mcp_hit_do_not_read_turns_or_build_again(self):
        conversation = self.commit(response={'recommendations': [{'sku_id': 43, 'name': '红茶', 'price': '12.30'}]})
        first_turn_id = f'turn-{conversation.turns.get().pk}'
        intent = {'action': 'SEARCH', 'required': {'price_basis': 'total'}, 'evidence': [{
            'field': 'required.price_basis', 'value': 'total', 'quote': '总价', 'source': 'CURRENT',
            'context_turn_id': first_turn_id,
        }]}
        conversation = self.commit(conversation, text='总价', response={
            'answer': '请联系 cache-fixture@example.com',
            'dialogue_state': DialogueState(status='pending', task='recommendation', purchase=intent).model_dump(),
        })
        cold = recent_context(conversation)
        self.assertEqual(cold[0]['product_references'][0]['sku_id'], 43)
        self.assertNotIn('price', cold[0]['product_references'][0])
        self.assertNotIn('cache-fixture@example.com', cold[1]['assistant_text'])
        self.assertEqual(cold[1]['budget_scope_evidence'][0]['context_turn_id'], first_turn_id)
        self.assertEqual(cold[1]['dialogue_state']['purchase']['evidence'][0]['source_id'], cold[1]['turn_id'])
        self.assertIsNotNone(self.raw_redis.get(self.cache_key(conversation)))
        writes = self.redis.set.call_count

        with self.access(conversation) as access, CaptureQueriesContext(connection) as queries, \
                patch('support_ai.context.context_from_turns') as project:
            self.assertEqual(access.history(), cold)
        self.assert_no_turn_query(queries)
        project.assert_not_called()
        self.assertEqual(self.redis.set.call_count, writes)

    def test_new_revision_supersedes_pending_task_and_late_old_cache(self):
        pending = DialogueState(status='pending', task='recommendation').model_dump()
        conversation = self.commit(response={'dialogue_state': pending})
        first = recent_context(conversation)
        self.assertEqual(active_state(first).status, 'pending')

        current = self.commit(conversation, text='取消', response={'dialogue_state': DialogueState().model_dump()})
        self.assertGreater(current.revision, conversation.revision)
        self.assertNotEqual(self.cache_key(conversation), self.cache_key(current))
        with self.assertRaises(ConversationConflict):
            recent_context(conversation, expected_revision=conversation.revision)

        context_cache.write(conversation.user_id, conversation.pk, conversation.revision, first,
                            timezone.now() + timedelta(seconds=30))
        history = recent_context(current)
        self.assertEqual(history[-1]['user_text'], '取消')
        self.assertEqual(active_state(history).status, 'idle')
        self.assertIsNotNone(self.raw_redis.get(self.cache_key(current)))
        self.assertEqual(recent_context(conversation), history)

    def test_revision_committed_during_cache_read_rejects_old_hit(self):
        conversation = self.commit(response={
            'dialogue_state': DialogueState(status='pending', task='recommendation').model_dump(),
        })
        recent_context(conversation)
        newer = []

        def cancel_while_reading(key):
            newer.append(self.commit(conversation, text='取消',
                                     response={'dialogue_state': DialogueState().model_dump()}))
            return self.raw_redis.get(key)

        self.redis.get.side_effect = cancel_while_reading
        try:
            with self.assertRaises(ConversationConflict):
                recent_context(conversation, expected_revision=conversation.revision)
        finally:
            self.redis.get.side_effect = None
        self.assertEqual(active_state(recent_context(newer[0])).status, 'idle')

    def test_revision_committed_during_cold_turn_read_cannot_publish_old_snapshot(self):
        conversation = self.commit()
        newer = []
        table = SupportTurn._meta.db_table.lower()

        def cancel_after_turn_query(execute, sql, params, many, context):
            result = execute(sql, params, many, context)
            if not newer and sql.lstrip().lower().startswith('select') and table in sql.lower():
                newer.append(None)
                newer[0] = self.commit(conversation, text='取消',
                                       response={'dialogue_state': DialogueState().model_dump()})
            return result

        with connection.execute_wrapper(cancel_after_turn_query):
            with self.assertRaises(ConversationConflict):
                recent_context(conversation, expected_revision=conversation.revision)
        self.redis.set.assert_not_called()
        self.assertEqual(recent_context(newer[0])[-1]['user_text'], '取消')

    def test_oldest_retained_turn_limits_expiry_and_hit_does_not_renew(self):
        conversation = self.commit(text='即将到期的问答')
        conversation = self.commit(conversation, text='仍有效的问答')
        now = timezone.now()
        oldest = now - timedelta(hours=24) + timedelta(seconds=40)
        conversation.turns.filter(sequence=1).update(created_at=oldest)
        key = self.cache_key(conversation)

        with patch('support_ai.context.timezone.now', return_value=now):
            self.assertEqual(len(recent_context(conversation)), 2)
            self.assertGreater(self.raw_redis.pttl(key), 0)
            _, deadline = context_cache.read(conversation.user_id, conversation.pk, conversation.revision, now)
            self.assertLessEqual(deadline, oldest + timedelta(hours=24))
            ttl = self.raw_redis.pttl(key)
            writes = self.redis.set.call_count
            self.assertEqual(len(recent_context(conversation)), 2)
            self.assertEqual(self.redis.set.call_count, writes)
            self.assertLessEqual(self.raw_redis.pttl(key), ttl)

        cutoff = oldest + timedelta(hours=24, milliseconds=1)
        with patch('support_ai.context.timezone.now', return_value=cutoff):
            self.assertEqual([turn['user_text'] for turn in recent_context(conversation)], ['仍有效的问答'])

    def test_scope_swaps_and_bad_signatures_fall_back_to_own_projection(self):
        first = self.commit(text='本账号会话甲')
        second = self.commit(text='本账号会话乙')
        foreign = self.commit(buyer=self.other, text='另一个账号')
        recent_context(first)
        captured = self.raw_redis.get(self.cache_key(first))
        for conversation, text in [(second, '本账号会话乙'), (foreign, '另一个账号')]:
            key = self.cache_key(conversation)
            self.assertNotEqual(key, self.cache_key(first))
            self.redis.set(key, captured, pxat=int(timezone.now().timestamp() * 1000) + 30000)
            self.assertEqual(recent_context(conversation)[0]['user_text'], text)

        self.redis.set(self.cache_key(second), 'damaged-json',
                       pxat=int(timezone.now().timestamp() * 1000) + 30000)
        self.assertEqual(recent_context(second)[0]['user_text'], '本账号会话乙')

    def test_signed_entry_with_wrong_payload_version_is_rebuilt(self):
        conversation = self.commit()
        current = recent_context(conversation)
        stale = [{**current[0], 'user_text': '旧结构文本'}]
        with patch.object(context_cache, 'VERSION', context_cache.VERSION + 1):
            context_cache.write(conversation.user_id, conversation.pk, conversation.revision, stale,
                                timezone.now() + timedelta(seconds=30))
        writes = self.redis.set.call_count
        self.assertEqual(recent_context(conversation), current)
        self.assertGreater(self.redis.set.call_count, writes)

    def test_foreign_or_deleted_conversation_is_rejected_before_mcp_cache_lookup(self):
        conversation = self.commit()
        recent_context(conversation)
        self.redis.reset_mock()
        with self.access(conversation, buyer=self.other) as access, self.assertRaises(McpServiceError) as denied:
            access.history()
        self.assertEqual(denied.exception.code, 'ACCESS_DENIED')
        self.redis.get.assert_not_called()

        SupportConversation.objects.filter(pk=conversation.pk).delete()
        with self.access(conversation) as access, self.assertRaises(McpServiceError) as deleted:
            access.history()
        self.assertEqual(deleted.exception.code, 'ACCESS_DENIED')
        self.redis.get.assert_not_called()

    def test_redis_read_and_write_failure_do_not_interrupt_context(self):
        conversation = self.commit(text='Redis 故障仍然可以续聊')
        self.redis.get.side_effect = RedisConnectionError('unavailable')
        self.redis.set.side_effect = RedisConnectionError('unavailable')
        self.assertEqual(recent_context(conversation)[0]['user_text'], 'Redis 故障仍然可以续聊')

    def test_rolled_back_turn_never_populates_shared_cache(self):
        conversation = self.commit()
        original = recent_context(conversation)
        self.redis.reset_mock()
        with transaction.atomic():
            uncommitted = self.commit(conversation, text='事务内的回复')
            self.assertEqual(recent_context(uncommitted)[-1]['user_text'], '事务内的回复')
            self.redis.get.assert_not_called()
            self.redis.set.assert_not_called()
            transaction.set_rollback(True)
        self.assertEqual(recent_context(conversation), original)
        self.assertIsNone(self.raw_redis.get(self.cache_key(uncommitted)))

    def test_empty_result_has_short_expiry_and_a_new_commit_reads_fresh_history(self):
        conversation = SupportConversation.objects.create(user=self.buyer)
        self.assertEqual(recent_context(conversation), [])
        self.assertGreater(self.raw_redis.pttl(self.cache_key(conversation)), 0)
        self.assertLessEqual(self.raw_redis.pttl(self.cache_key(conversation)), 15000)
        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(recent_context(conversation), [])
        self.assert_no_turn_query(queries)
        current = self.commit(conversation)
        self.assertEqual(len(recent_context(current)), 1)

    def test_history_window_and_character_budget_remain_bounded(self):
        conversation = None
        for number in range(8):
            conversation = self.commit(conversation, text=f'第{number}轮' + '茶' * 300,
                                       response={'answer': '茶' * 1500})
        history = recent_context(conversation)
        self.assertGreater(len(history), 0)
        self.assertLessEqual(len(history), 6)
        self.assertLessEqual(len(json.dumps(history, ensure_ascii=False)), 6000)
        self.assertTrue(history[-1]['user_text'].startswith('第7轮'))
        self.assertEqual(recent_context(conversation), history)

    def test_preview_uses_host_history_without_redis(self):
        history = [{'turn_id': 'turn-1', 'user_text': '预览问题', 'assistant_text': '预览回复',
                    'intent': 'recommendation'}]
        with self.access(preview_history=history) as access:
            self.assertEqual(access.history(), history)
        self.redis.get.assert_not_called()
        self.redis.set.assert_not_called()
