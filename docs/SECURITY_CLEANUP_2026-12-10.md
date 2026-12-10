# Repository injection cleanup — 10 December 2026

## Finding

The local SMS commit `6ca5866` was clean. Its parent was `a5839d0`, while
GitHub's `main` pointed to `ad3e5e1e7c39cfc3d067c387bfe4b5aa6fa4233e`.
The two parent updates shared `c001f97` as their parent. The remote update
contained the legitimate deployment work plus malicious changes in 16 paths.
The push rejection was a consequence of divergent history; the error itself
was not a malware diagnostic.

Confirmed injected behavior:

- `.vscode/eslint`: an obfuscated Node loader that discovers remote endpoints
  through Ethereum RPC, fetches a payload, evaluates it, and launches a detached
  hidden Node process. It was inspected as text and was never executed.
- `.vscode/tasks.json` and `.vscode/settings.json`: hidden folder-open execution
  and automatic tasks enabled.
- Eight ESLint, Vite, PostCSS, Tailwind and Metro configuration files: appended
  copies of the loader, concealed after long whitespace.
- Website, dashboard, mobile and WhatsApp gateway package scripts: `node init`
  added to startup/build commands.
- `.gitignore`: the exclusions for the VS Code dropper and task file removed.

## Cleanup

The cleanup integrates both histories without a force push. The application tree
is restored to the verified local SMS commit, which already contains the valid
deployment changes. All 16 malicious differences are removed; the SMS/language
changes remain intact. The only additional file is this report.

No live secrets, environment files, runtime uploads or provider settings were
changed. The original project folder was scanned separately and did not contain
the injected source files or startup hooks. Its Git metadata is read-only to this
session, so integration and publication use an isolated checkout.

Historical malicious commits remain in Git history; the current source tree is
cleaned. Do not run an old infected checkout. No history rewriting was performed.

## Verification

- Exact application-tree comparison against `6ca5866`.
- Repository security guard passed; **4 regression tests passed**.
- **58 voice, language, SMS and emergency regression tests passed**.
- Static checks identified the malicious loader signatures in all nine injected
  remote files without executing any of them.
- Whitespace/integrity check and confirmation that the cleanup commit contains
  both the local SMS commit and the inspected remote tip.

The GitHub push could not be completed from this session: Git's Windows shell
credential launcher failed, and a direct noninteractive credential-manager lookup
could not retrieve an existing GitHub sign-in. The reviewed merge is provided in
a verified Git bundle for the owner to import and push from their normal terminal.

This checks repository source and project startup paths, not the entire operating
system. It does not identify the actor or tool responsible for the injection.
Because the remote update contains an injected replacement for the clean update,
the repository owner should review GitHub write access, tokens, apps and force-push
permissions. Require the security check on protected `main` to block a similar
update from being merged or deployed through the normal workflow.
