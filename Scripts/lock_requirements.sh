#!/bin/sh
# Regenerate the hashed dependency locks from the files people edit (#134):
#   requirements.in      -> requirements.txt      (the bot: image, deploy, CI)
#   requirements-dev.in  -> requirements-dev.txt  (tests; consistent with the above)
#
# Usage, from anywhere in the repository:
#   sh Scripts/lock_requirements.sh            # keep existing pins where they still fit
#   sh Scripts/lock_requirements.sh --upgrade  # move every package to the newest allowed
#   sh Scripts/lock_requirements.sh --check    # fail if the locks are not what this script makes
#
# Only releases at least 7 days old are locked (the house package-age floor).
# The one exception is a verified security fix newer than that. Record it in
# requirements.in (or requirements-dev.in) as a comment line:
#   # security-fix: urllib3==2.8.0 GHSA-xxxx-xxxx-xxxx
# with the lowest release that fixes the advisory, raise the package's floor
# to the same version, and run the script. It locks exactly that version.
# Delete the line once the release is more than 7 days old.
#
# --check regenerates both locks into a temporary directory, keeping every
# existing pin, with the same age floor and the same recorded exceptions, and
# fails if the result differs from the committed files or cannot be resolved.
# CI runs it, so a lock edited by hand or by a bot fails before it is merged:
# a pin newer than 7 days without a security-fix line, a Dependabot security
# bump included, or Windows-only entries dropped (Dependabot resolves for Linux
# only).
#
# --check resolves against the live index, so it can start failing on main
# with no change here: a pinned release yanked, or a new file uploaded for a
# pinned version. Then relock with the script and commit the result.
#
# One lock serves every platform (--universal: Linux for the image and EC2,
# Windows and macOS for local runs), for Python 3.12 and later. The EC2 venv
# runs 3.12, the image 3.14, and CI tests both. numpy 2.5 needs 3.12.
# Needs uv: https://docs.astral.sh/uv/
set -eu

cd "$(dirname "$0")/.."

command -v uv >/dev/null 2>&1 || {
    echo "lock_requirements.sh: uv is not installed (https://docs.astral.sh/uv/)" >&2
    exit 1
}

upgrade=""
check=""
while [ $# -gt 0 ]; do
    case "$1" in
        --upgrade) upgrade="--upgrade" ;;
        --check) check=1 ;;
        --security-fix)
            echo "--security-fix is now a line in requirements.in:" >&2
            echo "  # security-fix: PACKAGE==VERSION ADVISORY-ID" >&2
            exit 2 ;;
        *) echo "lock_requirements.sh: unknown argument: $1" >&2; exit 2 ;;
    esac
    shift
done
if [ -n "$check" ] && [ -n "$upgrade" ]; then
    echo "--check takes no other option" >&2
    exit 2
fi

# The recorded exceptions: PACKAGE==VERSION words from "# security-fix:" lines.
fixes="$(sed -n 's/^#[[:space:]]*security-fix:[[:space:]]*\([^[:space:]]*==[^[:space:]]*\).*/\1/p' \
    requirements.in requirements-dev.in)"

lock() {
    # $1 input, $2 output, then extra uv arguments.
    in="$1"; out="$2"; shift 2
    for f in $fixes; do
        # An extra is not part of the name: litellm[mcp]==X -> litellm.
        name="${f%%==*}"; name="${name%%\[*}"
        set -- "$@" --exclude-newer-package "$name=false" --upgrade-package "$name==${f#*==}"
    done
    if [ -n "$upgrade" ]; then set -- "$@" --upgrade; fi
    set -- "$@" --exclude-newer "7 days"
    uv pip compile "$in" -o "$out" "$@" \
        --universal --python-version 3.12 --generate-hashes --quiet \
        --custom-compile-command "sh Scripts/lock_requirements.sh"
}

if [ -n "$check" ]; then
    tmp="$(mktemp -d)"
    trap 'rm -rf "$tmp"' EXIT
    # Same relative names as a normal run, so the annotations match.
    cp requirements.in requirements-dev.in requirements.txt requirements-dev.txt "$tmp/"
    if ! (
        cd "$tmp" &&
        lock requirements.in requirements.txt &&
        lock requirements-dev.in requirements-dev.txt -c requirements.txt
    ); then
        echo "lock_requirements.sh: the locks cannot be regenerated as committed." >&2
        echo "A pinned release may be newer than 7 days without a '# security-fix:'" >&2
        echo "line in requirements.in, or a pin may be below a floor." >&2
        exit 1
    fi
    status=0
    for f in requirements.txt requirements-dev.txt; do
        if ! diff -u "$f" "$tmp/$f"; then
            echo "lock_requirements.sh: $f is not what requirements*.in produce." >&2
            status=1
        fi
    done
    if [ "$status" -ne 0 ]; then
        echo "Regenerate it with: sh Scripts/lock_requirements.sh" >&2
        exit 1
    fi
    echo "requirements.txt and requirements-dev.txt match requirements*.in."
    exit 0
fi

lock requirements.in requirements.txt
lock requirements-dev.in requirements-dev.txt -c requirements.txt
echo "Locked requirements.txt and requirements-dev.txt. Run the tests, then commit all four files."
