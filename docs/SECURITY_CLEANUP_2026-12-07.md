# Repository security cleanup — 7 December 2026

## Confirmed finding

The locally available `origin/main` commit `9221013bb2c6ecc7eee7a5e022da7e5a3b222be8`
contains 15 additional malicious file changes compared with the original SMS-test
fix, `653c04c9136f72344f55fe8dde381c672b385603`. Both have parent
`2737ab24e51f8c68a94f11d45226fb074ce3e8bf` and the same commit subject.
This identifies the introduced source changes; it does not identify who made them.

The added JavaScript is an obfuscated remote-code loader. It discovers download
addresses through Ethereum RPC data, downloads a further payload, and launches a
hidden Node process. Hidden VS Code folder-open tasks and altered package scripts
provided additional execution paths. The downloaded payload was not fetched or
executed during this review. There is insufficient evidence to identify its final
purpose as cryptocurrency mining.

## Local remediation

- Deleted `.vscode/eslint` and `.vscode/tasks.json`.
- Restored `.gitignore`, all four affected package manifests, and the eight
  affected JavaScript build/lint/mobile configurations to the exact bytes in the
  original clean SMS-test commit.
- Set `task.allowAutomaticTasks` to its supported `"off"` value and removed the
  folder-open task from `.vscode/settings.json`. The setting's accepted values are
  documented in [VS Code's task documentation](https://code.visualstudio.com/docs/debugtest/tasks#_control-automatic-task-execution).
- Extended the repository guard to reject automatic tasks in workspace settings
  and tracked dropper files, including files deleted locally but still in the index.
- Added regression tests for these checks.
- Made backend, website, and dashboard CI jobs wait for the security guard, and
  included the guard regression tests in backend CI. Deployment still requires
  the guard and application checks to pass.

All 20 application files changed by the intervening receptionist commits remain
identical to local `HEAD`, allowing for Windows line-ending conversion.

## Validation

- Website: 43 tests passed in 13 files; production build passed.
- Admin dashboard: production build passed.
- Repository guard regression tests: 4 passed, covering both the observed boolean
  and the supported `"on"` automatic-task enablement values.
- Eight restored JavaScript configurations: syntax checks passed without executing
  those configurations.
- Workflow YAML parsed; security prerequisites and regression-test step checked.
- Repository security guard: all checks passed using a separate verification
  index that removes the two malicious tracked files. The project's real Git index
  remains unchanged because this session cannot write its Git metadata. Staging
  the deletions is necessary before the normal guard can pass against that index.
- All 15 infected paths were checked against the trusted reference or verified
  absent; the source scan found no remaining loader indicators.
- An additional static scan of 40,452 selected source, package, JavaScript
  dependency, and generated-build files found zero matches for the confirmed
  loader signatures. It excluded Git metadata, scratch files, Python environments,
  uploaded attachments, links/junctions, and files larger than 5 MB. This was a
  targeted indicator scan, not a general antivirus assessment.
- The local pre-commit hook was reviewed: it invokes the repository guard and
  rejects a commit if that guard fails.
- WhatsApp gateway tests could not start: its local dependencies are missing
  (`Cannot find module 'express'`). This is not reported as a passing test.
- Diff whitespace check passed with Windows carriage returns treated as line ends.

Application Python services were unchanged by this cleanup, so the backend suite
was not repeated for this patch.

## Publication and scope

At verification time, this session had neither writable project Git metadata nor
working Git access to GitHub. No cleanup commit or push was performed by the
session. The user chose to run the final Git commands locally. The local tracking
reference is not proof of GitHub's current state because a fresh fetch was blocked.

Run each command on a separate line from the repository root:

```bat
git add -A
python scripts/security_guard.py
git commit -m "Remove malicious startup loaders and harden repository checks"
git push origin main
```

Proceed to the commit and push only if the guard succeeds. A rejected push needs
review of the new remote changes; do not bypass it with a force push.

This is a cleanup of the current project files. It does not certify Windows,
installed extensions, credentials, or previously deployed copies as unaffected.
The infected historical commits remain in Git history; no history rewrite was
attempted.
