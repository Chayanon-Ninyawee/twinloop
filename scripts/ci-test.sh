#!/bin/sh
# The tests a job on GitHub can run (.github/workflows/test.yml): the test
# files that need no bubblewrap, browser, sway or QEMU, which the runners
# don't offer as they are. Which files those are stands in tests/ci-files.txt,
# with the reason for every file that is left out. This script only names
# files: it makes no test skip and picks none out of a file.
# It needs sh, awk, git and curl, and fetches uv if that is missing,
# which brings the Python that pyproject.toml asks for.
#
#   sh scripts/ci-test.sh          runs them
#   sh scripts/ci-test.sh --list   only says which files it would run
set -eu
cd "$(dirname "$0")/.."

files=$(awk '!/^#/ && $2 == "nothing" { print "tests/" $1 }' tests/ci-files.txt)
if [ -z "$files" ]; then
    echo "tests/ci-files.txt names no file to run" >&2
    exit 1
fi
if [ "${1:-}" = "--list" ] && [ $# -eq 1 ]; then
    echo "$files"
    exit 0
fi
if [ $# -gt 0 ]; then
    # No way to pick tests or leave some out: the job runs these files whole.
    echo "ci-test.sh takes nothing but --list" >&2
    exit 2
fi

if ! command -v uv >/dev/null 2>&1; then
    curl -LsSf https://astral.sh/uv/install.sh | sh
    PATH="$HOME/.local/bin:$PATH"
    export PATH
fi

# -rs: a test that skips itself is named with its reason, so the job's log shows it.
# shellcheck disable=SC2086  # the file names are meant to be split
exec uv run pytest -q -rs $files
