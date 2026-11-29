# Skip, scan, review

## Contents

- SKIP: lockfiles, vendored, generated, build output, snapshots, binary
- SCAN: manifests, notebooks, reformat-only, pure moves
- REVIEW: full lens treatment, domain checklists
- Precedence

Applied at triage, before fan-out, by `scripts/cru_globs.py` (keep the two in sync). Three
classes. The REVIEW domain checklists at the bottom are pasted into the finder prompt of
any agent whose files fall in that domain. `**/` matches zero or more directories; `*`
never crosses a `/`.

## SKIP — never reaches a reviewer

These dominate line counts, are not human-authored, and generate infinite meaningless
findings. Each gets one line in the Skipped table and nothing more.

**Lockfiles**
```
**/package-lock.json  **/yarn.lock  **/pnpm-lock.yaml  **/npm-shrinkwrap.json
**/poetry.lock  **/Pipfile.lock  **/uv.lock  **/Cargo.lock  **/go.sum
**/Gemfile.lock  **/composer.lock  **/pubspec.lock  **/mix.lock  **/flake.lock
```

**Vendored and installed**
```
**/vendor/**  **/node_modules/**  **/third_party/**  **/.venv/**  **/site-packages/**
**/Pods/**  **/Carthage/**  **/bower_components/**
```

**Generated** — by glob, or by content: a first KiB containing `@generated`,
`Code generated ... DO NOT EDIT`, or `auto-generated`.
```
**/*_pb2.py  **/*_pb2_grpc.py  **/*_pb.go  **/*.pb.go  **/*.pb.cc  **/*.pb.h
**/*_generated.*  **/*.generated.*  **/generated/**  **/__generated__/**
**/*.g.dart  **/*.freezed.dart  **/*.designer.cs  **/*_gen.go
**/openapi/**  **/swagger/**  (when the header marks them auto-generated)
**/schema.graphql  (when generated)  **/graphql/generated/**
```

**Build output and minified**
```
**/dist/**  **/build/**  **/out/**  **/target/**  **/.next/**  **/coverage/**
**/*.min.js  **/*.min.css  **/*.map  **/*.bundle.js
```

**Snapshots**
```
**/__snapshots__/**  **/*.snap  **/testdata/**/*.golden  **/*.approved.txt
```

**Binary** — decided by content, not glob: any `git diff --numstat` row whose added or
deleted column is literally `-`. One line in Skipped:
`<path> — binary, <old>→<new> bytes`

Two exceptions that ARE findings:
- a binary added under a source directory (possible smuggled artifact)
- any `.pem` / `.p12` / `.key` / `.jks` / `.keystore` added anywhere

## SCAN — narrow review, no general code lens

**Manifests** — `package.json`, `pyproject.toml`, `requirements*.txt`, `go.mod`,
`Cargo.toml`, `Gemfile`, `pom.xml`, `build.gradle*`, `*.csproj`, `pubspec.yaml`

Not skipped: a single added manifest line can be a bigger change than the rest of the PR.
Route to L13 supply-chain-config for dependency review only — never a general code lens.
SCAN files count as reviewable: a change that touches only manifests still launches
finders, and `plan` adds L13 when no other file changed.
Also check: does the lockfile agree with the manifest? A manifest change with no lockfile
change, or a lockfile with churn unrelated to the manifest change, is a finding.

**Notebooks** — `**/*.ipynb`. Never raw-diffed. Extract source cells for both sides:
```
jq -r '.cells[] | select(.cell_type=="code") | .source | join("")' <file>
```
Diff those. Outputs, `execution_count`, and metadata are never reviewed. No `jq` ⇒ SCAN
only, with a note. A single re-executed notebook otherwise produces a wall of base64 PNG
churn and near-zero signal.

**Reformat-only** — decided by content: empty under
`git diff -w --ignore-blank-lines --numstat` but non-empty without it. Excluded from
fan-out. If every file is reformat-only, launch zero agents.

**Renames and pure moves** — a rename (`R<nn>` under `-M20%`) whose numstat under `-w
--ignore-blank-lines` is `0 0` only moved. Note the move, review nothing. (Checking whether
`git diff -M -w` prints nothing does not work: a pure `git mv` still prints the rename
header.)

## REVIEW — full lens treatment, with domain routing

Application code gets the lens pool. Everything else gets a domain checklist instead —
applying application-code heuristics to Terraform misses the actual high-severity items.

| Domain | Paths | Checklist |
|---|---|---|
| **IaC** | `*.tf`, `*.tfvars`, `cloudformation/`, `pulumi/`, `*.bicep` | public CIDR (`0.0.0.0/0`), wildcard IAM (`Action: "*"`, `Resource: "*"`), unencrypted storage, public bucket ACL, deletion protection removed, state backend changed, secret in a variable default |
| **CI** | `.github/workflows/`, `.gitlab-ci.yml`, `Jenkinsfile`, `.circleci/`, `azure-pipelines.yml` | `pull_request_target` with a checkout of PR code and secrets in scope (**this is RCE against your CI — S0**), third-party action pinned by tag not full sha, `permissions` widened, secrets echoed or passed to an untrusted step, self-hosted runner on a fork trigger |
| **Container** | `Dockerfile*`, `docker-compose*.yml`, `*.containerfile` | base image on `:latest` or without a digest, running as root, secret in a build arg or ENV, `ADD` from a remote URL, `curl \| sh`, package cache not cleaned, port exposed beyond intent |
| **K8s / Helm** | `k8s/`, `helm/`, `*.yaml` with `apiVersion` | `privileged: true`, `hostNetwork`, no resource limits, secret as a literal env value, `imagePullPolicy: Always` on a mutable tag, RBAC wildcard |
| **SQL** | `*.sql`, `migrations/`, `alembic/` | L5 data-persistence in full |
| **Shell** | `*.sh`, `*.bash`, `*.zsh` | unquoted expansion, `set -euo pipefail` absent, `rm -rf` with an interpolated path, `curl \| sh`, temp file without `mktemp`, missing trap cleanup |
| **Tests** | `**/test_*.py`, `**/*_test.go`, `**/*.test.*`, `**/tests/**`, `**/spec/**`, `**/__tests__/**` | L4 only. Duplication, magic values, and length are NOT findings here. |
| **Docs** | `*.md`, `docs/`, `README*` | L14 only, and only where the prose describes code the diff changed. |

## Precedence

Content beats glob. A `dist/` file that a human clearly hand-edited is still SKIP — the
glob wins on generated paths — but a `*.min.js` under 200 lines that is not actually
minified is REVIEW. When in doubt, SCAN and say so in the Skipped table rather than
silently dropping.

The Skipped table is never omitted. A reader must be able to tell the difference between
"reviewed and clean" and "never looked at".
