import unittest
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from tools.runtime import dependencies as deps


def container(service, project='dadashop-ai-storage', root='E:/django/dadashop'):
    return {'Id': service, 'Name': '/example', 'Config': {'Labels': {
        'com.docker.compose.project': project, 'com.docker.compose.service': service,
        'com.docker.compose.project.config_files': root + '/compose.ai-storage.yml'}},
        'State': {'Status': 'running', 'Health': {'Status': 'healthy'}}}


class DependencyTests(unittest.TestCase):
    def test_foreign_workspace_is_not_selected(self):
        row = container('postgres', root='E:/other')
        self.assertIsNone(deps.service_key(row, 'E:/django/dadashop'))

    def test_shared_redis_requires_exact_name_and_labels(self):
        row = container('redis', project='tp-local', root='E:/other')
        self.assertIsNone(deps.service_key(row, 'E:/django/dadashop'))
        row['Name'] = '/tp-local-redis-1'
        self.assertEqual(deps.service_key(row, 'E:/django/dadashop'), 'redis')

    def test_missing_and_duplicate_services_fail_before_mutation(self):
        with self.assertRaises(RuntimeError):
            deps.select_services([], 'E:/django/dadashop')
        rows = [container('postgres'), container('postgres')]
        with self.assertRaises(RuntimeError):
            deps.select_services(rows, 'E:/django/dadashop')

    def test_created_or_starting_is_not_ready(self):
        row = container('paddleocr', project='dadashop-paddleocr')
        row['State']['Status'] = 'created'
        self.assertFalse(deps.ready(row))
        row['State'] = {'Status': 'running', 'Health': {'Status': 'starting'}}
        self.assertFalse(deps.ready(row))
        row['State']['Health']['Status'] = 'healthy'
        self.assertTrue(deps.ready(row))

    def test_start_reuses_running_container_and_never_recreates(self):
        row = container('postgres')
        with patch.object(deps, 'docker') as docker:
            deps.start_selected({'postgres': row})
        docker.assert_called_once_with('update', '--restart=no', 'postgres')

    def test_stopped_container_is_started_by_verified_id(self):
        row = container('postgres'); row['State']['Status'] = 'exited'
        with patch.object(deps, 'docker') as docker:
            deps.start_selected({'postgres': row})
        self.assertEqual(docker.call_args_list, [unittest.mock.call('update', '--restart=no', 'postgres'),
                                                unittest.mock.call('start', 'postgres')])

    def test_failed_health_cannot_be_reported_ready(self):
        row = container('postgres'); row['State']['Health']['Status'] = 'unhealthy'
        with patch.object(deps, 'inspect_rows', return_value=[row]):
            with self.assertRaises(RuntimeError):
                deps.wait_ready({'postgres': row}, timeout=0)

    def test_ocr_separates_host_and_worker_addresses_without_logging_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / '.scratch/paddleocr').mkdir(parents=True)
            (root / '.scratch/paddleocr/api-key').write_text('synthetic-key' * 3)
            row = {'HostConfig': {'PortBindings': {'8080/tcp': [
                {'HostIp': '127.0.0.1', 'HostPort': '19080'}]}}}
            from unittest.mock import MagicMock
            response = MagicMock()
            response.__enter__.return_value.read.return_value = json.dumps(
                {'ready': True, 'identity': {'revision': 'a' * 64}}).encode()
            with patch.object(deps, 'ROOT', root), patch.object(deps.urllib.request, 'build_opener') as opener:
                opener.return_value.open.return_value = response
                deps.configure_ocr({'paddleocr': row})
            host = (root / '.scratch/runtime/ocr-host.env').read_text()
            worker = (root / '.scratch/paddleocr/client.env').read_text()
            self.assertIn('http://127.0.0.1:19080', host)
            self.assertIn('http://host.docker.internal:19080', worker)
            self.assertIn('AI_PADDLEOCR_REVISION=' + 'a' * 64, worker)

    def test_non_loopback_ocr_binding_is_rejected(self):
        row = {'HostConfig': {'PortBindings': {'8080/tcp': [
            {'HostIp': '0.0.0.0', 'HostPort': '19080'}]}}}
        with self.assertRaises(RuntimeError):
            deps.configure_ocr({'paddleocr': row})

    def test_running_monitor_with_failed_http_probe_is_not_ready(self):
        row = {'HostConfig': {'PortBindings': {'9090/tcp': [
            {'HostIp': '127.0.0.1', 'HostPort': '9091'}]}}}
        with patch.object(deps.urllib.request, 'build_opener') as opener:
            opener.return_value.open.side_effect = OSError('not ready')
            self.assertFalse(deps.monitor_ready('prometheus', row))
