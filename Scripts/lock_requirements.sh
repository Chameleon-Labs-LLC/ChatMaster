#!/bin/sh
# Regenerate the hashed dependency locks from the files people edit (#134):
#   requirements.in      -> requirements.txt      (the bot: image, deploy, CI)
#   requirements-dev.in  -> requirements-dev.txt  (tests; consistent with the above)
#
# Usage, from anywhere in the repository:
#   sh Scripts/lock_requirements.sh                    # keep existing pins where they still fit
#   sh Scripts/lock_requirements.sh --upgrade          # move every package to the newest allowed
#   sh Scripts/lock_requirements.sh --security-fix urllib3==2.8.0
#   sh Scripts/lock_requirements.sh --check            # fail if the locks are not what this script makes
#
# Only releases at least 7 days old are locked (the house package-age floor).
# --security-fix PACKAGE==VERSION is the exception for a verified security
# fix: it lifts the floor for that one package and locks exactly VERSION, which
# should be the lowest release that fixes the advisory. Raise the package's
# floor in requirements.in to the same version, and name the advisory in the
# commit. It can be given more than once.
#
# --check regenerates both locks into a temporary directory, keeping every
# existing pin, and fails if the result differs from the committed files. CI
# runs it, so a lock edited by hand or by a bot (Dependabot resolves for Linux
# only and can drop Windows-only entries) fails before it is merged. It skips
# the age floor, so a reviewed security bump inside the 7 days still passes.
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
# Space-separated PACKAGE==VERSION words; split on purpose in lock().
fixes=""
while [ $# -gt 0 ]; do
    case "$1" in
        --upgrade) upgrade="--upgrade" ;;
        --check) check=1 ;;
        --security-fix)
            case "${2:-}" in
                ?*==?*) fixes="$fixes $2" ;;
                *) echo "--security-fix needs PACKAGE==VERSION" >&2; exit 2 ;;
            esac
            shift ;;
        *) echo "lock_requirements.sh: unknown argument: $1" >&2; exit 2 ;;
    esac
    shift
done
if [ -n "$check" ] && { [ -n "$upgrade" ] || [ -n "$fixes" ]; }; then
    echo "--check takes no other option" >&2
    exit 2
fi

lock() {
    # $1 input, $2 output, then extra uv arguments.
    in="$1"; out="$2"; shift 2
    for f in $fixes; do
        set -- "$@" --exclude-newer-package "${f%%==*}=false" --upgrade-package "$f"
    done
    if [ -n "$upgrade" ]; then set -- "$@" --upgrade; fi
    if [ -z "$check" ]; then set -- "$@" --exclude-newer "7 days"; fi
    uv pip compile "$in" -o "$out" "$@" \
        --universal --python-version 3.12 --generate-hashes --quiet \
        --custom-compile-command "sh Scripts/lock_requirements.sh"
}

if [ -n "$check" ]; then
    tmp="$(mktemp -d)"
    trap 'rm -rf "$tmp"' EXIT
    # Same relative names as a normal run, so the annotations match.
    cp requirements.in requirements-dev.in requirements.txt requirements-dev.txt "$tmp/"
    (
        cd "$tmp"
        lock requirements.in requirements.txt
        lock requirements-dev.in requirements-dev.txt -c requirements.txt
    )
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
