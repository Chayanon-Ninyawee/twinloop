#!/bin/sh
# What a release job does, on GitHub, Forgejo and GitLab alike: the CI files
# only call this. It needs git, curl and python3 (3.11 or newer), and the
# whole history with its tags (for the list of changes).
#
#   sh scripts/ci-release.sh            in a job that runs for a tag v<version>
#   sh scripts/ci-release.sh --dry-run  builds and says what it would publish
set -eu
cd "$(dirname "$0")/.."

python3 scripts/release.py check ${RELEASE_TAG:-}

if ! command -v uv >/dev/null 2>&1; then
    curl -LsSf https://astral.sh/uv/install.sh | sh
    PATH="$HOME/.local/bin:$PATH"
    export PATH
fi

rm -rf dist
uv build

# The wheel must install and start by itself, without this folder's code.
smoke=$(mktemp -d)
trap 'rm -rf "$smoke"' EXIT
(cd "$smoke" && uv run --no-project --isolated --with "$OLDPWD"/dist/*.whl twinloop --help >/dev/null)
echo "the wheel installs and starts"

python3 scripts/release.py publish ${RELEASE_TAG:-} "$@"
