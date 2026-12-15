"""Start this workspace's existing Docker dependencies without recreating data services."""
import argparse
import json
from pathlib import Path
import subprocess
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
REQUIRED = ('postgres', 'redis', 'ollama', 'paddleocr', 'reranker',
            'jaeger', 'collector', 'prometheus', 'knowledge-worker')
PROJECTS = {
    'postgres': ('dadashop-ai-storage', 'tea_saas-ai-storage'),
    'ollama': ('dadashop-ai-storage', 'tea_saas-ai-storage'),
    'paddleocr': ('dadashop-paddleocr', 'tea_saas-paddleocr'),
    'reranker': ('dadashop-reranker', 'tea_saas-reranker'),
    'knowledge-worker': ('tea_saas-knowledge-worker', 'dadashop-knowledge-worker'),
    **{s: ('dadashop-agent-observability', 'tea_saas-agent-observability')
       for s in ('jaeger', 'collector', 'prometheus')},
}


def docker(*args):
    result = subprocess.run(['docker', *args], capture_output=True, text=True,
                            encoding='utf-8', timeout=60)
    if result.returncode:
        # Never print inspect output (which can contain environment secrets).
        raise RuntimeError('Docker command failed: ' + ' '.join(args[:2]))
    return result.stdout


def inspect_rows(ids):
    return json.loads(docker('inspect', *ids)) if ids else []


def service_key(row, root):
    labels = row['Config'].get('Labels') or {}
    project, service = (labels.get('com.docker.compose.' + key) for key in ('project', 'service'))
    if (project, service, row['Name']) == ('tp-local', 'redis', '/tp-local-redis-1'):
        return 'redis'
    prefix = str(root).replace('\\', '/').rstrip('/').casefold() + '/'
    files = labels.get('com.docker.compose.project.config_files', '').split(',')
    owned = any(p.replace('\\', '/').casefold().startswith(prefix) for p in files)
    if owned and project in PROJECTS.get(service, ()):
        return service
    return None


def select_services(rows, root=ROOT):
    selected = {}
    for row in rows:
        key = service_key(row, root)
        if key:
            if key in selected:
                raise RuntimeError('Duplicate dependency: ' + key)
            selected[key] = row
    missing = set(REQUIRED) - selected.keys()
    if missing:
        raise RuntimeError('Provision existing Compose services first; missing: ' + ', '.join(sorted(missing)))
    return {key: selected[key] for key in REQUIRED}


def start_selected(selected):
    for key, row in selected.items():
        docker('update', '--restart=no', row['Id'])
        if row['State']['Status'] != 'running':
            docker('start', row['Id'])
        print('Dependency started: ' + key, flush=True)


def ready(row):
    return (row['State']['Status'] == 'running' and
            row['State'].get('Health', {}).get('Status', 'healthy') == 'healthy')


def monitor_ready(key, row):
    probes = {'collector': ('13133/tcp', '/'), 'jaeger': ('16686/tcp', '/'),
              'prometheus': ('9090/tcp', '/-/ready')}
    if key not in probes:
        return True
    port, path = probes[key]
    bindings = row['HostConfig']['PortBindings'].get(port, [])
    if len(bindings) != 1 or bindings[0]['HostIp'] != '127.0.0.1':
        raise RuntimeError('Monitor requires exactly one loopback binding: ' + key)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open('http://127.0.0.1:' + bindings[0]['HostPort'] + path, timeout=3) as response:
            return response.status == 200
    except (OSError, ValueError):
        return False


def configure_ocr(selected):
    """Use the running service identity; keep credentials only in ignored local files."""
    row = selected['paddleocr']
    bindings = row['HostConfig']['PortBindings']['8080/tcp']
    if len(bindings) != 1 or bindings[0]['HostIp'] != '127.0.0.1':
        raise RuntimeError('OCR requires exactly one loopback binding')
    host_url = 'http://127.0.0.1:' + bindings[0]['HostPort']
    key = (ROOT / '.scratch/paddleocr/api-key').read_text(encoding='utf-8').strip()
    request = urllib.request.Request(host_url + '/ready', headers={'Authorization': 'Bearer ' + key})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=5) as response:
        identity = json.load(response)
    import re
    revision = identity.get('identity', {}).get('revision', '')
    if not identity.get('ready') or not re.fullmatch('[0-9a-f]{64}', revision):
        raise RuntimeError('OCR identity is not ready')
    # The source tree is already mounted read-only in the existing Worker.
    # Reach the host binding without creating or changing Docker networks.
    worker_url = 'http://host.docker.internal:' + bindings[0]['HostPort']
    for path, url, hosts in ((ROOT / '.scratch/paddleocr/client.env', worker_url, 'host.docker.internal'),
                             (ROOT / '.scratch/runtime/ocr-host.env', host_url, '127.0.0.1')):
        lines = [f'AI_PADDLEOCR_BASE_URL={url}', f'AI_PADDLEOCR_ALLOW_HTTP_HOSTS={hosts}',
                 'AI_PADDLEOCR_MODEL=PaddleOCR-VL-1.6-0.9B', f'AI_PADDLEOCR_REVISION={revision}',
                 f'AI_PADDLEOCR_API_KEY={key}', 'AI_PADDLEOCR_TIMEOUT_SECONDS=300']
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('\n'.join(lines) + '\n', encoding='utf-8')


def wait_ready(selected, timeout=900):
    deadline, last_notice = time.monotonic() + timeout, 0
    while True:
        rows = {r['Id']: r for r in inspect_rows([r['Id'] for r in selected.values()])}
        pending = [key for key, row in selected.items()
                   if not ready(rows[row['Id']]) or not monitor_ready(key, rows[row['Id']])]
        if not pending:
            print('All selected Docker dependencies ready.', flush=True)
            return
        failed = [key for key in pending if rows[selected[key]['Id']]['State']['Status'] in ('exited', 'dead')]
        if failed or time.monotonic() >= deadline:
            raise RuntimeError('Dependencies not ready: ' + ', '.join(failed or pending))
        if time.monotonic() - last_notice >= 15:
            print('Waiting for: ' + ', '.join(pending), flush=True)
            last_notice = time.monotonic()
        time.sleep(2)


def ensure_engine():
    try:
        docker('info', '--format', '{{.ServerVersion}}')
        return
    except RuntimeError:
        print('Starting Docker Desktop...', flush=True)
    docker('desktop', 'start')
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        try:
            docker('info', '--format', '{{.ServerVersion}}')
            return
        except RuntimeError:
            time.sleep(2)
    raise RuntimeError('Docker Desktop engine did not become ready')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--phase', choices=('infrastructure', 'worker', 'all', 'policy'), default='all')
    parser.add_argument('--timeout', type=int, default=900)
    args = parser.parse_args()
    ensure_engine()
    selected = select_services(inspect_rows(docker('ps', '-aq').split()))
    record = ROOT / '.scratch/runtime/docker-dependencies.json'
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps({k: {'id': r['Id'], 'name': r['Name'],
        'restart_before': r['HostConfig']['RestartPolicy']['Name']}
        for k, r in selected.items()}, indent=2), encoding='utf-8')
    if args.phase == 'policy':
        for row in selected.values():
            docker('update', '--restart=no', row['Id'])
        return
    subset = {k: r for k, r in selected.items() if args.phase == 'all' or
              (k == 'knowledge-worker') == (args.phase == 'worker')}
    if args.phase in ('worker', 'all'):
        # Infrastructure is warmed first in the all path as well.
        infrastructure = {k: r for k, r in selected.items() if k != 'knowledge-worker'}
        if args.phase == 'all':
            start_selected(infrastructure)
        wait_ready(infrastructure, args.timeout)
        configure_ocr(selected)
        worker = selected['knowledge-worker']
        if worker['State']['Status'] == 'running':
            docker('restart', worker['Id'])
        subset = {'knowledge-worker': inspect_rows([worker['Id']])[0]}
    start_selected(subset)
    wait_ready(subset, args.timeout)


if __name__ == '__main__':
    main()
