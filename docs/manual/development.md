# Logs, usage, tests, and working on twinloop itself

Where the logs are, where tokens and time went, and how to work on twinloop with twinloop. Part of the [twinloop manual](README.md).

## Logs

Every event and permission decision is written as JSONL to
`~/.local/state/twinloop/logs/<session>.jsonl`. You can override this with
`$TWINLOOP_LOG_DIR` or `$XDG_STATE_HOME`. The log is never written inside the
project. Of a dropped or pasted file it holds the name and size, never what is in it.

### Where the tokens and the time went (`:usage`)

```
:usage
this conversation: 2 tasks · 1 goal · 41 min · 912,400 new tokens
goals (the latest 10 of 19, oldest first):
  12-27 14:03  ✓ passed
    A new command :usage shows where the tokens and the time went
    1 round · 38 min · 870,000 new tokens
    agent 700,000 · reviewer 90,000 · tester 50,000 · sub-agents 30,000 · draft 0
days (the last 7):
  2026-12-27  5 tasks · 2 goals · 95 min · 2,345,678 new tokens
```

| Command | What it does |
|---|---|
| `:usage` | One screen: this conversation, the latest 10 goals of this project, and the last 7 days. |
| `:usage all` | Every goal and every day there are logs for. |

- For a goal: its first line, whether its check passed or why it stopped, its rounds and minutes, its new tokens, and who used them:
  the agent, the reviewer, the tester, sub-agents, your side questions (`:btw`, named only if you asked some while it ran), and the
  draft it came from (which ran before the goal, so it isn't in the goal's tokens).
- For a day: tasks that were no goals, goals, the minutes of those that ended, and the new tokens of everything that ran,
  also compactions and memory cleanup. New tokens are what your limits count: cached ones that were only read aren't among them.
- It is counted from twinloop's own logs of this project and nothing else: no model, no program, nothing of an engine's own files.
  It saves nothing, and works while a task runs. Delete the logs, and it has nothing to show.
- "not recorded" means the logs don't hold that number, and twinloop doesn't guess: who used a goal's tokens and what its draft
  took is only logged since `:usage` exists, and a goal that was cut off (twinloop was closed) has no end in the log.

## Working on twinloop with twinloop

Run an installed copy, not the repo: the copy runs the box and the permission checks, so the
agent can't change the code that is guarding it. Run from the repo itself, twinloop refuses to start with a box.

```sh
uv tool install --force --from ~/git/twinloop twinloop   # a stable copy in ~/.local/share/uv/tools
twinloop -C ~/git/twinloop
```

- Changes the agent makes take effect when you reinstall (same command)
  and restart ([`:restart`](conversations.md#restarting-after-a-reinstall-restart)). Do that yourself after reviewing; if the agent tries, it
  asks (network, outside the project).
- The agent runs the test suite in the box, without asking.
- The live tests need your login and the network, so they ask:
  `TWINLOOP_OUTSIDE=1 uv run pytest -q -m live`.
- Commits happen in the box and come to your repo after the task. Pushing asks.
- At first start, trust `CLAUDE.md`: it holds the architecture and the
  rules the agent must follow.

## Tests

```sh
uv run pytest            # offline: fake engine + fake SDK client
uv run pytest -m live    # real CLI, uses your login: the box, a goal, messages during a task, settings can't skip the policy
```

The offline tests run up to 12 at once (`pytest-xdist`): about 1.5 minutes on 16 cores, and 11.5 with `-n0`, one after another.
Live tests, and tests picked with `::` or `-k`, always run one after another.

## Releases

On GitHub nobody sets a version number or pushes a tag: [release-please](https://github.com/googleapis/release-please)
works both out from the commit messages.

1. Work on a branch and merge it into `main` with a pull request.
2. After every merge, release-please opens or updates one pull request named like "chore(main): release 0.2.0". It
   holds the next version (in `pyproject.toml`, `uv.lock` and `.release-please-manifest.json`) and the new part of
   `CHANGELOG.md`.
3. Merge that pull request when you want the release. That makes the tag `v0.2.0` and the release, and a second job
   builds the wheel and the source archive, tries the wheel, and attaches both.

What a commit message's first word does:

| First line starts with | Next version | In the changelog |
|---|---|---|
| `feat:` | a minor step (0.1.0 to 0.2.0) | Features |
| `fix:` | a patch step (0.1.0 to 0.1.1) | Bug Fixes |
| `feat!:`, `fix!:` or a `BREAKING CHANGE:` line | a minor step below 1.0.0, a major step from then on | marked as breaking |
| `docs:`, `test:`, `refactor:`, `perf:`, `chore:`, `ci:`, `style:` | a patch step | its own section |
| anything else | none | not listed |

- **Every commit with one of these words counts:** the release pull request appears with the first one after a
  release, and a `feat:` among them makes it a minor step. A commit without such a word is left out. Upper or lower
  case is the same (`Docs:`), and a reverted commit is listed like the one it reverts.
- **"Rebase and merge" drops a commit that changes no file,** so an empty commit can't add a line to the changelog.
- **With a squash merge** only the pull request's title counts, so give it the prefix.
- **Never change the version by hand** in `pyproject.toml`, `uv.lock` or `.release-please-manifest.json`: the three
  must say the same, and release-please raises them together.
- **Two settings on GitHub**, both under Settings: in Actions, General, switch on "Allow GitHub Actions to create and
  approve pull requests", or the release pull request can't be opened. And protect `main` (Branches, or Rules) so that
  it only changes through pull requests; twinloop can't do that for you.
- **The tests don't run in the job.** They need bubblewrap, a real browser, sway and QEMU, which the forges' runners
  don't offer as they are. Run `uv run pytest` yourself before you merge.
- **A version like `0.3.0rc1`** is marked as a pre-release.
- **Running the second job again does no harm:** a file the release already has is left alone.
- **Nothing is sent to PyPI.**
- **Seen on GitHub (2026-12-29):** the release pull request, with the version raised in all three files and the
  changelog. Not seen yet: merging it, the tag and the job that attaches the files.

### Forgejo and GitLab

They have no release-please. There a pushed tag `v<version>` makes the release, and the tag must name the version in
`pyproject.toml`, or the job stops before anything is built. With GitHub as the main repository that is the tag
release-please made, so a mirror needs nothing more.

Each forge's CI file calls the same `scripts/ci-release.sh` for the build and the files:

| Forge | File | Where the built files go |
|---|---|---|
| GitHub | `.github/workflows/release.yml` (after release-please) | attached to the release |
| Forgejo (Codeberg), Gitea | `.forgejo/workflows/release.yml` | attached to the release |
| GitLab | `.gitlab-ci.yml` | the project's package registry, linked from the release |

- **The job's own token** is used (`github.token`, `CI_JOB_TOKEN`): you set up no secret. On GitHub the workflow asks
  for `contents: write`; if your repository's settings forbid that for workflows, allow it under Settings, Actions.
- **Forgejo:** `runs-on: docker` is the usual label of a runner; change it to your instance's. The runner's image needs
  git, curl and python3 (3.11 or newer).
- **Not tried on the real forges yet:** the requests were tested against a stand-in server on this computer, after
  each forge's documentation.

To see what the build job would do, without sending anything (the tag must be the version `pyproject.toml` says):

```sh
GITHUB_ACTIONS=true GITHUB_REPOSITORY=you/twinloop GITHUB_TOKEN=x RELEASE_TAG=v0.1.0 sh scripts/ci-release.sh --dry-run
```
