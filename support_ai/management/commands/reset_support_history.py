"""Explicit preview/apply for the focused-query assistant contract cutover."""
import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from support_ai import history_reset as reset


class Command(BaseCommand):
    help = ('Freeze/preview assistant conversations and owned order-page mappings; '
            'apply only with an exact signed plan and external stopped/drained writer proof. '
            'Never clears browser storage, MCP request directories, or business caches.')
    requires_system_checks = []

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group(required=True)
        mode.add_argument('--preview', action='store_true')
        mode.add_argument('--apply', action='store_true')
        parser.add_argument('--plan', required=True, help='New preview file, or the same signed file for apply/resume')
        parser.add_argument('--expected-database-name', required=True)
        parser.add_argument('--expected-system-identifier', required=True)
        parser.add_argument('--expected-redis-run-id', required=True)
        parser.add_argument('--expected-redis-db', type=int, required=True)
        parser.add_argument('--drain-proof', help='External JSON evidence for every stopped/drained assistant writer')
        parser.add_argument('--confirm', help='Exact RESET-SUPPORT-HISTORY token printed by preview')

    def handle(self, *args, **options):
        try:
            if options['preview'] and (options['confirm'] or options['drain_proof']):
                raise reset.ResetRefused('Preview does not accept apply confirmation or drain proof')
            if options['apply'] and (not options['confirm'] or not options['drain_proof']):
                raise reset.ResetRefused('Apply requires the preview confirmation and external drain-proof file')
            target, client = reset.require_targets(
                options['expected_database_name'], options['expected_system_identifier'],
                options['expected_redis_run_id'], options['expected_redis_db'])
            if options['preview']:
                plan = reset.preview(target, client, options['plan'])
                output = {'mode': 'preview', 'plan_id': plan['plan_id'], 'target': target,
                          'plan_fingerprint': reset.fingerprint(plan),
                          'conversations': len(plan['conversations']),
                          'turns': sum(row['turn_count'] for row in plan['conversations']),
                          'redis_prefix': reset.PREFIX, 'owned_redis_keys': len(plan['redis_keys']),
                          'protected_counts': plan['protected_counts_before'],
                          'confirmation': reset.confirmation(plan)}
            else:
                proof = json.loads(Path(options['drain_proof']).read_text(encoding='utf-8-sig'))
                output = reset.apply(options['plan'], target, client, proof, options['confirm'])
            self.stdout.write(json.dumps(output, ensure_ascii=False, sort_keys=True))
        except reset.ResetRefused as error:
            raise CommandError(str(error)) from None
        except FileExistsError:
            raise CommandError('Plan/progress file already exists; preserve it and use the same frozen plan to resume') from None
        except Exception:
            # Driver exceptions can contain SQL, credentials, keys, or values.
            raise CommandError('History cutover failed; keep assistant writers stopped, inspect progress, and resume the same frozen plan') from None
