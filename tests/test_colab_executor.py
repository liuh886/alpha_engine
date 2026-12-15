"""Hermetic transport contracts; real CPU acceptance is recorded separately."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import zipfile
from types import SimpleNamespace

import pytest

from src.cli.main import main
from src.research import colab_executor as executor
from src.research.cloud_exchange import ExchangeError
from src.research.code_snapshot import EXTRA_SOURCE, MANIFEST, digest, freeze_code, identity, resolve_revision
from src.research.study_workspace import study_template


@pytest.fixture
def job(tmp_path, monkeypatch):
    root = tmp_path / 'repo'
    root.mkdir()
    for name in EXTRA_SOURCE:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('# synthetic source\n')
    pool = 'configs/research_universes/us_selected_equities_v2.yaml'
    source = 'data/research/market_evidence/us/catalog.json'
    data = 'data/csv_clean/FAKE.csv'
    for name in [pool, source, data]:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{}')
    for args in [('init', '-q'), ('add', 'src', 'configs'),
                 ('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'fixture')]:
        subprocess.run(['git', *args], cwd=root, check=True, capture_output=True)
    spec = tmp_path / 'study.json'
    specification = study_template()
    specification['hypothesis_name'] = '云端模型与数据验收'
    spec.write_text(json.dumps(specification, ensure_ascii=False), encoding='utf-8')
    recipe = tmp_path / 'recipe.json'
    recipe.write_text(json.dumps({
        'schema_version': 'alpha_research_exchange_v1', 'study_id': 'us_tech_vol_reversal_v1',
        'market': 'us', 'pool_id': 'us_selected_equities_v2', 'data_cutoff': '2026-09-04',
        'repo_revision': resolve_revision(root), 'source_manifest_path': source,
        'source_manifest_sha256': digest(root / source), 'owner_approved_private_cloud_copy': True,
        'rights_class': 'private_cloud_research_allowed',
        'inputs': [{'path': name, 'sha256': digest(root / name), 'role': role}
                   for name, role in [(pool, 'pool_spec'), (source, 'source_manifest'), (data, 'data')]],
    }))
    proof = {'request': {'as_of_cutoff': '2026-09-04'}, 'data_hash': 'd' * 64, 'source_manifest_hashes': {}}
    monkeypatch.setattr(executor, 'input_proof', lambda *args: proof)
    return root, spec, recipe, tmp_path / 'job'


class FakeCLI:
    calls = []
    fail_execute = False
    fail_cleanup = False

    def __init__(self, directory, timeout):
        self.job_dir = directory
        self.session = 'alpha-' + json.loads((directory / 'job.json').read_text())['job_id'][:16]

    def call(self, *args, cleanup=False):
        self.calls.append(args)
        if args[0] == 'stop' and self.fail_cleanup:
            raise ExchangeError('synthetic stop failure')

    def upload(self, local, remote):
        self.calls.append(('upload', remote))

    def execute(self, script):
        self.calls.append(('execute',))
        if self.fail_execute:
            raise ExchangeError('synthetic runtime failure')
        plan = executor.check_job(self.job_dir)
        source = json.loads((self.job_dir / 'source-identity.json').read_text())
        receipt = {'study_id': plan['study_id'], 'study_hash': 'a' * 64, 'status': 'ready',
                   'folds': [],
                   'research_only': True, 'trade_ready': False, 'git_commit': plan['revision'],
                   'code_source_sha256': {'pipeline': next(iter(source['files'].values()))},
                   'experiment_receipt': json.loads((self.job_dir / 'study-spec.json').read_text(encoding='utf-8'))}
        raw = json.dumps(receipt).encode()
        with zipfile.ZipFile(self.job_dir / 'server.zip', 'w') as archive:
            archive.writestr('study-receipt.json', raw)
            archive.writestr('manifest.json', json.dumps({'job_identity': identity(plan),
                'input_proof': plan['input_proof'], 'receipt_sha256': hashlib.sha256(raw).hexdigest()}))

    def download(self, remote, local):
        self.calls.append(('download',))
        shutil.copyfile(self.job_dir / 'server.zip', local)

    def wait_result(self, remote):
        pass


@pytest.fixture
def cloud(monkeypatch):
    FakeCLI.calls = []
    FakeCLI.fail_execute = FakeCLI.fail_cleanup = False
    monkeypatch.setattr(executor, 'ColabCLI', FakeCLI)
    return FakeCLI


def test_source_snapshot_is_deterministic_and_detects_tampering(job, tmp_path):
    root, *_ = job
    first, second = tmp_path / 'one.zip', tmp_path / 'two.zip'
    frozen = freeze_code(root, first)
    assert frozen['sha256'] == freeze_code(root, second)['sha256']
    isolated = tmp_path / 'isolated'
    with zipfile.ZipFile(first) as archive:
        archive.extractall(isolated)
    assert resolve_revision(isolated) == resolve_revision(root)
    (isolated / EXTRA_SOURCE[0]).write_text('tampered')
    with pytest.raises(ValueError, match='hash mismatch'):
        resolve_revision(isolated, root)


def test_prepare_allocates_no_vm_and_freezes_inputs(job, cloud):
    root, spec, recipe, directory = job
    result = executor.run_colab_study(root=root, spec=spec, recipe=recipe, job_dir=directory, prepare_only=True)
    assert result['status'] == 'prepared' and cloud.calls == []
    assert executor.check_job(directory)['study_id'] == 'us_tech_vol_reversal_v1'


@pytest.mark.parametrize('name', ['code.zip', 'inputs.zip', 'study-spec.json', 'job.json', 'source-identity.json'])
def test_resume_rejects_changed_inputs_before_provisioning(job, cloud, name):
    root, spec, recipe, directory = job
    executor.prepare(root, spec, recipe, directory, 300)
    (directory / name).write_bytes(b'tampered')
    with pytest.raises((ValueError, ExchangeError, zipfile.BadZipFile)):
        executor.run_colab_study(root=root, job_dir=directory, resume=True)
    assert cloud.calls == []


def test_remote_success_and_resume_do_not_repeat_compute(job, cloud):
    root, spec, recipe, directory = job
    first = executor.run_colab_study(root=root, spec=spec, recipe=recipe, job_dir=directory)
    assert first['status'] == 'ready' and first['evidence_review'] == 'unreviewed'
    original = Path(first['receipt_path']).read_bytes()
    second = executor.run_colab_study(root=root, job_dir=directory, resume=True)
    assert Path(second['receipt_path']).read_bytes() == original
    assert len([call for call in cloud.calls if call[0] == 'execute']) == 1
    assert len([call for call in cloud.calls if call[0] == 'stop']) == 1
    assert json.loads((directory / 'cleanup.json').read_text())['status'] == 'terminated'


def test_interrupt_after_durable_checkpoint_resumes_without_refit(job, cloud, monkeypatch):
    root, spec, recipe, directory = job
    accept = executor.accept_result
    monkeypatch.setattr(executor, 'accept_result', lambda *args: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        executor.run_colab_study(root=root, spec=spec, recipe=recipe, job_dir=directory)
    assert (directory / 'result.zip').exists()
    monkeypatch.setattr(executor, 'accept_result', accept)
    assert executor.run_colab_study(root=root, job_dir=directory, resume=True)['status'] == 'ready'
    assert len([call for call in cloud.calls if call[0] == 'execute']) == 1


def test_runtime_failure_still_releases_owned_session(job, cloud):
    cloud.fail_execute = True
    root, spec, recipe, directory = job
    with pytest.raises(ExchangeError, match='runtime failure'):
        executor.run_colab_study(root=root, spec=spec, recipe=recipe, job_dir=directory)
    assert cloud.calls[-1][0] == 'stop'


def test_cleanup_failure_is_reported_as_failure(job, cloud):
    cloud.fail_cleanup = True
    root, spec, recipe, directory = job
    with pytest.raises(ExchangeError, match='cleanup failed'):
        executor.run_colab_study(root=root, spec=spec, recipe=recipe, job_dir=directory)
    assert json.loads((directory / 'cleanup.json').read_text())['status'] == 'cleanup_failed'


def test_tampered_result_is_never_admitted(job, cloud):
    root, spec, recipe, directory = job
    executor.run_colab_study(root=root, spec=spec, recipe=recipe, job_dir=directory)
    with zipfile.ZipFile(directory / 'result.zip', 'a') as archive:
        archive.writestr('unexpected.txt', 'bad')
    with pytest.raises(ExchangeError, match='members'):
        executor.run_colab_study(root=root, job_dir=directory, resume=True)


def test_missing_cloud_inputs_fail_in_existing_cli(tmp_path, capsys):
    assert main(['--root', str(tmp_path), 'research', 'study', 'run', '--executor', 'colab',
                 '--job-dir', str(tmp_path / 'job')]) == 2
    assert 'requires --spec' in capsys.readouterr().out


def test_bootstrap_retry_does_not_launch_duplicate_worker(job, tmp_path, monkeypatch):
    root, spec, recipe, directory = job
    plan = executor.prepare(root, spec, recipe, directory, 300)
    remote = tmp_path / 'remote'
    remote.mkdir()
    parts = {}
    for name in ['code.zip', 'inputs.zip', 'study-spec.json']:
        shutil.copyfile(directory / name, remote / name)
        parts[name] = [name]
    launches = []
    monkeypatch.setattr(subprocess, 'Popen', lambda *args, **kwargs: launches.append(args) or SimpleNamespace(pid=1))
    source = executor.bootstrap(plan, parts).replace("pathlib.Path('/content')", f'pathlib.Path({str(remote)!r})')
    exec(compile(source, '<bootstrap>', 'exec'), {})
    exec(compile(source, '<bootstrap>', 'exec'), {})
    assert len(launches) == 1
    assert (remote / ('alpha-' + plan['job_id']) / 'status.json').exists()


def test_transfer_retries_once_without_repeating_execution(job, monkeypatch):
    root, spec, recipe, directory = job
    executor.prepare(root, spec, recipe, directory, 300)
    monkeypatch.setenv('ALPHA_COLAB_COMMAND_JSON', '["python"]')
    monkeypatch.setenv('ALPHA_COLAB_STATE_DIR', '/home/test/private-state')
    cli = executor.ColabCLI(directory, 300)
    calls = []

    def flaky(*args, **kwargs):
        calls.append(args)
        if len(calls) == 1:
            raise ExchangeError('transient transfer')

    monkeypatch.setattr(cli, 'call', flaky)
    cli.upload(spec, '/content/spec.json')
    assert len(calls) == 2 and all(call[0] == 'upload' for call in calls)
    assert cli.config.startswith('/home/test/private-state/')
    assert not cli.config.startswith(str(directory))


def test_unapproved_recipe_never_allocates_compute(job, cloud):
    root, spec, recipe, directory = job
    contents = json.loads(recipe.read_text())
    contents['owner_approved_private_cloud_copy'] = False
    recipe.write_text(json.dumps(contents))
    with pytest.raises(ExchangeError, match='approval'):
        executor.run_colab_study(root=root, job_dir=directory, spec=spec, recipe=recipe)
    assert cloud.calls == []


def test_incomplete_exchange_is_rejected_before_allocating_compute(job, cloud, monkeypatch):
    root, spec, recipe, directory = job
    monkeypatch.setattr(executor, 'input_proof', lambda candidate, _: {
        'request': {'as_of_cutoff': '2026-09-04'}, 'data_hash': 'd' * 64,
        'source_manifest_hashes': {'corporate_actions': 'a' * 64} if candidate == root else {},
    })
    with pytest.raises(ExchangeError, match='omits or changes'):
        executor.run_colab_study(root=root, job_dir=directory, spec=spec, recipe=recipe)
    assert cloud.calls == []


def test_ingest_colab_result_writes_immutable_local_receipt_and_is_idempotent(job, cloud):
    root, spec, recipe, directory = job
    payload = executor.run_colab_study(
        root=root, job_dir=directory, spec=spec, recipe=recipe, ingest_local=True
    )
    ingress = payload['local_ingress']
    assert ingress['status'] == 'ingested'
    assert ingress['evidence_review'] == 'unreviewed'
    assert ingress['research_only'] is True
    assert ingress['trade_ready'] is False
    local_path = Path(ingress['local_receipt_path'])
    assert local_path.is_file()
    assert local_path.is_relative_to(root / 'artifacts' / 'research_studies')
    assert Path(ingress['private_receipt_path']).is_file()

    second = executor.ingest_colab_result(directory, root)
    assert second['status'] == 'already_ingested'
    assert second['study_hash'] == ingress['study_hash']

    # Tampered candidate receipt is rejected
    cand = directory / 'incoming_unreviewed' / 'study-receipt.json'
    tampered = json.loads(cand.read_text(encoding='utf-8'))
    tampered['trade_ready'] = True
    cand.write_text(json.dumps(tampered), encoding='utf-8')
    with pytest.raises(ExchangeError, match='local ingress identity'):
        executor.ingest_colab_result(directory, root)
