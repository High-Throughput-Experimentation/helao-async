# Repo origin check: design

Follow-up to `2026-12-17-versions-page-design.md` (section "Follow-up") and the
`helao` CLI overhaul (`2026-12-17-helao-cli-design.md`).

## Goal

Show, for the parent repo and each nested `helao/deploy/*` repo of a running
checkout, how its branch stands against its upstream on origin: up to date,
ahead, behind, both, or rewritten upstream. Show it on the Reflex `/versions`
page and in `helao status`.

## Rulings

- **Freshness:** the launcher fetches in the background (fetch only, never pull),
  and every display carries an "as of" time, the repo's last fetch.
- **Ahead count:** reflog-aware, the count `helao switch` already uses to refuse
  dropping unpushed work. One helper serves both.
- **Remote hosts:** included. Each FastAPI server's `/versions` payload carries
  the upstream state of its own host's checkout, kept fresh by that host's
  launcher.

## 1. Data

### `helao/helpers/version_info.py`

`unpushed_commits(repo, ref, upstream_ref, extra_hashes=()) -> list[str] | None`

- Commits reachable from `ref` that were never on `upstream_ref`: `git rev-list
  <ref> --stdin` with every hash in `upstream_ref`'s reflog, its current value
  and `extra_hashes` fed `^`-negated on stdin (a long reflog overflows the 32k
  Windows command line).
- `None` when git fails.
- Moved out of `helao/cli/git_ops.switch_repo`. `switch_repo` calls it with
  `extra_hashes` = the origin hashes it read before its own fetch, so its
  refusal behaviour and messages are unchanged. `git_ops` imports `version_info`
  inside `git()` and `switch_repo()`; the first `git()` call loads it before any
  git process runs, so the "imports nothing after git has run" rule holds.

`upstream_state(repo) -> dict`, keys:

| key | type | meaning |
|---|---|---|
| `branch` | str or None | current branch; `None` when HEAD is detached |
| `upstream` | str or None | upstream short name, e.g. `origin/unstable`; `None` when unset |
| `ahead` | int or None | `len(unpushed_commits(repo, "HEAD", upstream))` |
| `behind` | int or None | `rev-list --count HEAD..@{u}` |
| `rewritten` | int or None | commits in `HEAD` not on the current upstream, minus `ahead`: commits once on origin and since dropped by a force-push |
| `fetched_at` | str or None | mtime of the repo's `FETCH_HEAD` (`git rev-parse --git-path FETCH_HEAD`), ISO 8601 with offset; `None` if never fetched |
| `error` | str or None | short reason when git failed or timed out |

- Counts compare the checkout's current HEAD, not the HEAD launched. A
  launched-versus-current mismatch stays the job of the existing `drift` flag.
- Detached HEAD or no upstream: counts are `None`.
- The upstream comes from a locale-free `git for-each-ref` with
  `%(upstream:track)`. `[gone]` with the tracking ref really deleted means no
  upstream; a broken tracking ref gives `error` = `broken upstream ref`.
- Local git only (`rev-list`, `reflog`, `rev-parse`), never the index. Runs under
  `_git`'s 10 s timeout. Never raises.

`upstream_text(state) -> str`, used by both page and CLI (the CLI must not
import UI code):

| state | text |
|---|---|
| `error` set | `unknown (<error>)` |
| `branch` None | `detached` |
| `upstream` None | `no upstream` |
| `fetched_at` None | `never fetched` |
| `rewritten` > 0 | `rewritten upstream: pull needed` |
| ahead 0, behind 0 | `up to date` |
| otherwise | `N ahead`, `N behind`, or `N ahead, M behind` |

### Non-interactive git

Local git calls run with `GIT_TERMINAL_PROMPT=0` added to the inherited
environment. Network calls (fetch, pull) use `git_env(repo)`, which also sets
`GCM_INTERACTIVE=never` and `GIT_SSH_COMMAND` = the existing command (the env
var, else the repo's `core.sshCommand`, else `ssh`) + ` -o BatchMode=yes`. It
leaves `GIT_SSH_COMMAND` unset when only `GIT_SSH` is configured. A host without
credentials fails fast instead of hanging on a prompt. There is no
`GIT_NONINTERACTIVE_ENV` constant.

### Background fetch in the launcher

- A daemon thread in `launch.py`, started beside the hot-reload watcher, runs
  `git fetch --quiet --prune` on every repo `discover_git_repos` returns, every
  `version_check.fetch_minutes` minutes (new optional config block; absent means
  10; 0 disables). First fetch at startup.
- 60 s timeout per repo; the subprocess is killed on expiry.
- Fetch only, never pull: it cannot trigger a hot-reload restart. It needs no
  lock: `git fetch` takes its own ref locks, and hot-reload and note1's autopull
  retry on their next poll.
- Logging: one WARNING when a repo starts failing, one INFO when it recovers,
  nothing on success.
- Not started by a visualizer-only launcher (`liveonly`/`gpvis`): its group's
  full launcher already fetches the same checkout.
- A `--reconnect` launcher does start it. After `CTRL-d` the original launcher
  has exited, so nothing else would fetch.

### `/versions` payload

`repos[name]` (FastAPI servers, from `version_info.base_payload`) gains the
`upstream_state` fields, computed per request off the event loop (the route
already runs in `asyncio.to_thread`). `head`, `date`, `dirty` stay cached from
startup, because they describe what the process loaded.

Bokeh and Reflex snapshot files are unchanged: their host is the launch host,
which the page reads live (section 2).

## 2. Display

### `/versions` page

- **Repos table** (launch host): existing columns (repo, launched HEAD, date,
  dirty) plus `branch`, `upstream`, `status`, `as of`.
  - `collect()` in `helao/ui/shared/versions.py` computes `upstream_state` for
    each launch-record repo itself (`asyncio.to_thread`), because the Reflex
    process runs on the launch host. On mount and Refresh only.
  - `status` text is `upstream_text`. `behind`, `rewritten`, `never fetched` and
    `unknown` use `REFLEX_WARNING_TEXT_CLASS`. `ahead` alone is plain: unpushed
    work is normal on a development host.
  - `as of` goes through `_when` (local time). It is a warning when older than
    3 x `fetch_minutes` (from the config; 10 when absent; no staleness warning
    when 0).
- **Remote hosts table:** rendered only when an online server reports a host
  other than the launch host. External servers (config entries with no code
  key) count too, and are the only ones that can run on another host. One row
  per (host, repo): host, repo, branch, status, as of, from the first online
  server on that host. A payload without the upstream fields (older code) shows
  `n/a`.

### `helao status`

After all groups, one checkout block for the local checkout (`REPO_ROOT`). It
prints when no group is running too; the exit code is unchanged.

```
goldenreflex  monitor: attached  root: /tmp/helao-reflex
  SIM              action        pid 12345    :8001
checkout /path/to/helao-async  (fetched 12:04, 7 min ago)
  helao-async  unstable  origin/unstable  up to date
  hte          main      origin/main      3 behind
```

- The header's fetch time is the oldest `fetched_at` among the repos, in local
  time; `never fetched` when any repo has none.
- `--fetch`: run `git fetch --quiet --prune` on each repo first (non-interactive,
  60 s timeout per repo). A failure prints one line for that repo; the status
  continues.
- `--no-repos`: skip the block (for scripts that parse server lines).
- Local checkout only. The CLI makes no HTTP calls, and no config spans hosts
  yet; add remote repos if one does.

## 3. Errors and compatibility

- `upstream_state` never raises; a git failure or timeout fills `error` and
  leaves the other fields `None`. The page and the CLI both show
  `unknown (<reason>)`.
- The fetch thread is a daemon and never blocks `CTRL-x` or launcher exit.
- A server on older code answers `/versions` without upstream fields; the page
  shows `n/a` and never errors.
- `helao switch` output and behaviour are unchanged; its existing tests are the
  gate for the extraction.
- The `/versions` route list does not change, so no route pins move.

## 4. Tests

Temporary git repos with a bare origin; no network.

- `unpushed_commits` / `upstream_state`: up to date, ahead, behind, ahead and
  behind, rewritten (force-pushed origin), no upstream, detached, never fetched,
  git missing from `PATH`.
- `upstream_text`: every row of its table.
- Fetch thread: `fetch_minutes: 0` starts no thread; failure then success logs
  once each (fake fetch); a `liveonly` launcher starts none.
- Non-interactive env: `_git` and `git_ops` fetches carry
  `GIT_TERMINAL_PROMPT=0`.
- `collect()`: attaches local upstream state to launch-record repos; the remote
  table appears only for a foreign host and tolerates a payload without the
  fields.
- `helao status`: checkout block with and without running groups; `--no-repos`
  drops it; `--fetch` fetches each repo and a failure prints one line.
- Existing `helao switch` tests pass unchanged.
- Live on `goldenreflex` (scratch config copy with `fetch_minutes: 1`): local
  commit shows `1 ahead`; reset back one commit shows `1 behind`; `as of`
  advances after one interval.
