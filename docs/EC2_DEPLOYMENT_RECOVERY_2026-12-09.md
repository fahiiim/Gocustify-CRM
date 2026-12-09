# EC2 deployment failure and recovery

The supplied run failed during Git synchronization, before Docker build/start. Git attempted to restore tracked files inside `Mabdel Backend/private_uploads` and received `Permission denied`. The deployment script assigns media ownership to the container's app user and removes access for unrelated users; the SSH deploy user therefore cannot restore those tracked paths. `.gitignore` and `git clean -e` do not protect files already tracked by Git from a hard reset.

The login page's "Backend is not reachable" alert indicates API connectivity failure, not an incorrect password. The supplied log does not establish whether the old API container is stopped, unhealthy or unreachable through Nginx. That needs checking on EC2 after the deployment is retried.

## Fix

- The workflow fetches Git objects, loads the synchronization helper from the CI-tested commit and updates application source without checking out runtime uploads or local secrets. It works with legacy tracked media and with a fresh `--no-checkout` clone.
- The helper preserves local `.env` values and both upload directories, removes obsolete application source, and updates the Git index/HEAD without refreshing or rewriting media paths. Deployment jobs are serialized.
- `deploy_ec2.sh` deploys the synchronized checkout; it no longer performs a second destructive Git checkout/reset.
- Docker build context excludes uploads, private uploads and local environment files, avoiding both permission errors and copying runtime customer files into images.
- Upload permissions remain restricted. There is no recursive world-writable permission change.
- Failed Nginx validation/reload or failed API `/ready` checks now fail the job. A failed readiness loop cannot print successful deployment.

## Publish and retry

Commit and push the changed workflow, deployment helper/script, Docker ignore file, regression tests and this note. Then run the workflow for that new commit. Re-running the old failed workflow uses the old bootstrap and will hit the same failure.

The EC2 host needs Python with `tarfile.data_filter` support; Python 3.12 is recommended. The deployment helper stops before source changes if that support is absent.

The workflow preserves the manual environment files in `/home/ubuntu/persistent_env`. It does not change API keys, database settings, login credentials or application data. The main deployment script still refuses a rollout when its active-call check fails or reports ongoing calls.

If the new job reaches readiness but still fails, inspect on the EC2 host:

```sh
cd '/home/ubuntu/Mabdel/Mabdel Backend'
docker compose -f docker-compose.prod.yml ps
docker compose -f docker-compose.prod.yml logs --tail=100 api
curl --fail --max-time 5 http://127.0.0.1:8000/ready
sudo nginx -t
```

Keep logs private; they can contain customer or provider diagnostics. Local testing cannot establish that the live API has recovered. This session has no configured EC2 SSH alias and did not perform a live rollout.

## Legacy tracked uploads

The repository still contains tracked runtime files. The fix protects live server copies even if a later commit removes them from Git. To stop tracking these files while keeping local copies, run these commands in the development checkout before the cleanup commit:

```text
git rm -r --cached --ignore-unmatch -- "Mabdel Backend/uploads" "Mabdel Backend/private_uploads"
```

The existing ignore rules already cover those directories. Review whether any historical upload content needs separate repository-history cleanup; this fix does not rewrite Git history or delete customer files. Project Git metadata was not changed in this session.

## Validation

Regression checks exercise real temporary Git repositories, tracked/untracked media preservation, environment preservation, stale-source removal, fresh clones, protected-path exclusion, workflow wiring and fatal readiness checks. Linux CI also exercises inaccessible directory permissions and Bash syntax; those Linux-specific checks cannot run natively on Windows.

Final local result: **14 passed, 2 skipped in 9.13 seconds**, including deployment regressions, database lifecycle and security-guard regressions. The skipped checks are the Linux permissions and Bash syntax checks described above; they remain enabled on the Ubuntu CI runner. The fresh-checkout test constructs an isolated object database/empty worktree without invoking a network transport. Repository security scanning, Python/YAML parsing and `git diff --check` also passed.

No project commit, push, live server change or customer-file deletion was performed.
