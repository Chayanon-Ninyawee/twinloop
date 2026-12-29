#!/bin/sh
# What a release job does, on GitHub, Forgejo and GitLab alike: the CI files
# only call this. It needs git, curl and python3 (3.11 or newer), and the
# whole history with its tags (for the list of changes).
#
#   sh scripts/ci-release.sh            in a job that runs for a tag v<version>
#   sh scripts/ci-release.sh --dry-run  builds and says what it would publish
set -eu
cd "$(dirname "$0")/.."

# The tag is the version. It is written into this copy only: pyproject.toml
# is put back at the end, so that a try on your own computer changes nothing.
work=$(mktemp -d)
cp pyproject.toml "$work/pyproject.toml"
trap 'cp "$work/pyproject.toml" pyproject.toml; rm -rf "$work"' EXIT
python3 scripts/release.py stamp ${RELEASE_TAG:-}

if ! command -v uv >/dev/null 2>&1; then
    curl -LsSf https://astral.sh/uv/install.sh | sh
    PATH="$HOME/.local/bin:$PATH"
    export PATH
fi

rm -rf dist
uv build

# The wheel must install and start by itself, without this folder's code.
mkdir "$work/smoke"
(cd "$work/smoke" && uv run --no-project --isolated --with "$OLDPWD"/dist/*.whl twinloop --help >/dev/null)
echo "the wheel installs and starts"

python3 scripts/release.py publish ${RELEASE_TAG:-} "$@"
