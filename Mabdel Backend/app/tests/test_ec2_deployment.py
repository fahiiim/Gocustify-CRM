"""Exercise source synchronization against isolated, real Git repositories."""
import importlib.util
import asyncio
import os
from pathlib import Path
import subprocess
import shutil
from types import SimpleNamespace
from datetime import timedelta

import httpx

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("ec2_sync", ROOT / "deploy/sync_checkout.py")
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)
guard_spec = importlib.util.spec_from_file_location("ec2_call_guard", ROOT / "deploy/check_active_calls.py")
call_guard = importlib.util.module_from_spec(guard_spec)
guard_spec.loader.exec_module(call_guard)


def git(repo, *args):
    result = subprocess.run(["git", "-C", str(repo), "-c", "user.name=Deployment Test",
        "-c", "user.email=deployment@example.test", "-c", "commit.gpgsign=false",
        "-c", "core.hooksPath=" + str(repo / "empty-hooks"), *args],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def write(repo, path, content):
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)
    return target


@pytest.fixture
def repository(tmp_path):
    root = tmp_path / "application"
    root.mkdir()
    git(root, "init", "-b", "main")
    write(root, "service.py", "old source")
    write(root, "obsolete/module.py", "remove this old module")
    write(root, "Mabdel Backend/uploads/photo.jpg", "old repository photo")
    write(root, "Mabdel Backend/private_uploads/documents/file.pdf", "old repository PDF")
    write(root, "Mabdel Backend/.env", "old tracked example secret")
    write(root, "Mabdel Backend/.env.example", "old example")
    git(root, "add", ".")
    git(root, "commit", "-m", "Fixture before deployment")
    old = git(root, "rev-parse", "HEAD")
    write(root, "service.py", "new source")
    write(root, "new_module.py", "new module")
    write(root, "Mabdel Backend/uploads/photo.jpg", "new repository photo")
    write(root, "Mabdel Backend/private_uploads/documents/file.pdf", "new repository PDF")
    write(root, "Mabdel Backend/.env", "new repository secret")
    write(root, "Mabdel Backend/.env.example", "new example")
    git(root, "rm", "obsolete/module.py")
    git(root, "add", ".")
    git(root, "commit", "-m", "Fixture deployment target")
    new = git(root, "rev-parse", "HEAD")
    git(root, "reset", "--hard", old)
    return root, new


def test_sync_updates_source_without_overwriting_tracked_media_or_secrets(repository):
    repo, target = repository
    private = write(repo, "Mabdel Backend/private_uploads/documents/file.pdf", "live customer PDF")
    public = write(repo, "Mabdel Backend/uploads/photo.jpg", "live customer image")
    secret = write(repo, "Mabdel Backend/.env", "live local secret")
    extra = write(repo, "Mabdel Backend/private_uploads/new/file.pdf", "untracked customer PDF")
    write(repo, "Mabdel Website/.env.production", "frontend configuration")
    write(repo, "orphan.py", "obsolete untracked source")
    sync.sync_checkout(repo, target, "main")
    assert (repo / "service.py").read_text() == "new source"
    assert (repo / "new_module.py").read_text() == "new module"
    assert not (repo / "obsolete/module.py").exists()
    assert not (repo / "orphan.py").exists()
    assert private.read_text() == "live customer PDF"
    assert public.read_text() == "live customer image"
    assert secret.read_text() == "live local secret"
    assert extra.read_text() == "untracked customer PDF"
    assert (repo / "Mabdel Website/.env.production").read_text() == "frontend configuration"
    assert (repo / "Mabdel Backend/.env.example").read_text() == "new example"
    assert git(repo, "rev-parse", "HEAD") == target
    sync.sync_checkout(repo, target, "main")
    assert private.read_text() == "live customer PDF"


def test_files_removed_from_git_remain_in_live_upload_storage(repository):
    repo, _ = repository
    git(repo, "rm", "-r", "--cached", "Mabdel Backend/uploads", "Mabdel Backend/private_uploads")
    git(repo, "commit", "-m", "Fixture stops tracking runtime data")
    target = git(repo, "rev-parse", "HEAD")
    private = repo / "Mabdel Backend/private_uploads/documents/file.pdf"
    sync.sync_checkout(repo, target, "main")
    assert private.read_text() == "old repository PDF"


def test_fresh_no_checkout_repository_does_not_materialize_tracked_runtime_files(repository, tmp_path):
    source, _ = repository
    target = tmp_path / "fresh-clone"
    target.mkdir()
    git(target, "init", "-b", "main")
    # Seed an isolated object database without invoking a transport or the host's
    # unavailable MSYS shell. This is the empty worktree/index left by --no-checkout.
    shutil.copytree(source / ".git/objects", target / ".git/objects", dirs_exist_ok=True)
    commit = git(source, "rev-parse", "HEAD")
    git(target, "update-ref", "refs/remotes/origin/main", commit)
    git(target, "update-ref", "refs/heads/main", commit)
    sync.sync_checkout(target, "origin/main", "main")
    assert (target / "service.py").read_text() == "old source"
    assert (target / "Mabdel Backend/.env.example").is_file()
    assert not (target / "Mabdel Backend/.env").exists()
    assert not (target / "Mabdel Backend/private_uploads").exists()
    assert not (target / "Mabdel Backend/uploads").exists()


def test_source_sync_does_not_resolve_paths_inside_protected_storage(repository, monkeypatch):
    repo, target = repository
    original = Path.resolve
    def guarded(path, *args, **kwargs):
        if path.is_relative_to(repo) and sync.protected(path.relative_to(repo).as_posix()):
            raise AssertionError("Source deployment accessed protected runtime storage")
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "resolve", guarded)
    sync.sync_checkout(repo, target, "main")
    assert (repo / "service.py").read_text() == "new source"


@pytest.mark.skipif(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), reason="Requires ordinary Linux file permissions")
def test_app_owned_upload_directory_is_not_traversed_by_source_sync(repository):
    repo, target = repository
    private = repo / "Mabdel Backend/private_uploads"
    private.chmod(0)
    try:
        sync.sync_checkout(repo, target, "main")
        assert (repo / "service.py").read_text() == "new source"
    finally:
        private.chmod(0o700)


def test_sync_rejects_a_nested_directory_instead_of_mutating_another_checkout(repository):
    repo, target = repository
    with pytest.raises(RuntimeError, match="exact application checkout"):
        sync.sync_checkout(repo / "Mabdel Backend", target, "main")
    assert (repo / "service.py").read_text() == "old source"


def test_workflow_bootstraps_source_sync_without_hard_reset_or_checkout():
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8-sig"))
    deploy = workflow["jobs"]["deploy"]
    script = deploy["steps"][0]["with"]["script"]
    assert "git clone --no-checkout" in script
    assert "git reset --hard" not in script and "git checkout" not in script
    assert "deploy/sync_checkout.py" in script and 'python3 "$SYNC_HELPER"' in script
    assert 'REVISION="${{ github.sha }}"' in script and '"$REVISION" --branch' in script
    assert deploy["concurrency"]["cancel-in-progress"] is False


def test_docker_build_excludes_private_runtime_data_and_readiness_failure_is_fatal():
    ignored = (ROOT / "Mabdel Backend/.dockerignore").read_text().splitlines()
    assert "uploads/" in ignored and "private_uploads/" in ignored and ".env.*" in ignored
    script = (ROOT / "deploy/deploy_ec2.sh").read_text(encoding="utf-8-sig")
    assert "git reset --hard" not in script and "git checkout" not in script
    assert 'if [ "$BACKEND_READY" != true ]; then' in script
    failure = script.split('if [ "$BACKEND_READY" != true ]; then', 1)[1].split("fi", 1)[0]
    assert "exit 1" in failure
    assert "127.0.0.1:8000/ready" in script
    assert script.index("umask 022") < script.index("npm install")
    assert 'exec -T api python - < "$APP_DIR/deploy/check_active_calls.py"' in script
    assert "ACTIVE_CALLS=" not in script


def test_live_call_guard_ignores_stale_history_without_mutating_it(mock_db):
    from app.utils.helpers import utc_now
    asyncio.run(mock_db.call_logs.insert_one({'status': 'ringing', 'created_at': utc_now() - timedelta(days=7)}))
    asyncio.run(mock_db.settings.insert_one({'type': 'telnyx_web_voice_runtime_v1', 'connection_id': 'browser-456'}))
    seen = []
    def provider(request):
        seen.append(request)
        assert request.method == 'GET' and request.url.host == 'api.telnyx.com'
        assert request.headers['authorization'] == 'Bearer offline-key'
        return httpx.Response(200, json={'data': []})
    config = SimpleNamespace(TELNYX_API_KEY='offline-key', TELNYX_VOICE_APPLICATION_ID='voice-123')
    result = asyncio.run(call_guard.check_active_calls(mock_db, config, transport=httpx.MockTransport(provider)))
    assert call_guard.report(result) == 0 and result['ignored_stored_records'] == 1
    assert {r.url.path for r in seen} == {'/v2/connections/voice-123/active_calls', '/v2/connections/browser-456/active_calls'}
    assert asyncio.run(mock_db.call_logs.find_one({}))['status'] == 'ringing'


def test_live_call_guard_blocks_a_provider_call_even_without_a_database_record(mock_db):
    config = SimpleNamespace(TELNYX_API_KEY='offline-key', TELNYX_VOICE_APPLICATION_ID='voice-123')
    provider = httpx.MockTransport(lambda request: httpx.Response(200, json={'data': [{'call_control_id': 'active-call'}]}))
    result = asyncio.run(call_guard.check_active_calls(mock_db, config, transport=provider))
    assert result['active_count'] == 1 and call_guard.report(result) == 3


@pytest.mark.parametrize('status,body', [(401, {'error': 'private-provider-detail'}), (503, {}), (200, {}), (200, [])])
def test_live_call_guard_blocks_unverified_provider_state_without_exposing_details(mock_db, status, body):
    config = SimpleNamespace(TELNYX_API_KEY='offline-key', TELNYX_VOICE_APPLICATION_ID='voice-123')
    provider = httpx.MockTransport(lambda request: httpx.Response(status, json=body))
    with pytest.raises(call_guard.CallCheckUnavailable) as error:
        asyncio.run(call_guard.check_active_calls(mock_db, config, transport=provider))
    assert 'private-provider-detail' not in str(error.value)


def test_live_call_guard_timeout_is_not_treated_as_zero_calls(mock_db):
    config = SimpleNamespace(TELNYX_API_KEY='offline-key', TELNYX_VOICE_APPLICATION_ID='voice-123')
    def provider(request):
        raise httpx.ReadTimeout('private detail', request=request)
    with pytest.raises(call_guard.CallCheckUnavailable, match='timed out'):
        asyncio.run(call_guard.check_active_calls(mock_db, config, transport=httpx.MockTransport(provider)))


def test_unconfigured_call_guard_allows_empty_installation_but_blocks_unknown_unfinished_calls(mock_db):
    from app.utils.helpers import utc_now
    config = SimpleNamespace(TELNYX_API_KEY=None, TELNYX_VOICE_APPLICATION_ID=None)
    asyncio.run(mock_db.call_logs.insert_one({'status': 'in_progress', 'ended_at': utc_now()}))
    result = asyncio.run(call_guard.check_active_calls(mock_db, config))
    assert call_guard.report(result) == 0
    asyncio.run(mock_db.call_logs.insert_one({'status': 'ringing'}))
    with pytest.raises(call_guard.CallCheckUnavailable, match='unfinished call record'):
        asyncio.run(call_guard.check_active_calls(mock_db, config))


@pytest.mark.skipif(os.name == "nt", reason="Bash syntax validation runs on the Linux CI runner")
def test_linux_deployment_shell_syntax():
    subprocess.run(["bash", "-n", str(ROOT / "deploy/deploy_ec2.sh")], check=True)
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8-sig"))
    bootstrap = workflow["jobs"]["deploy"]["steps"][0]["with"]["script"]
    bootstrap = bootstrap.replace("${{ github.ref_name }}", "main").replace("${{ github.sha }}", "a" * 40)
    subprocess.run(["bash", "-n"], input=bootstrap, text=True, check=True)
