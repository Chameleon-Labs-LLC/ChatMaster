#!/bin/sh
# Regenerate the hashed dependency locks from the files people edit (#134):
#   requirements.in      -> requirements.txt      (the bot: image, deploy, CI)
#   requirements-dev.in  -> requirements-dev.txt  (tests; consistent with the above)
#
# Usage, from anywhere in the repository:
#   sh Scripts/lock_requirements.sh                       # keep existing pins where they still fit
#   sh Scripts/lock_requirements.sh --upgrade             # move every package to the newest allowed
#   sh Scripts/lock_requirements.sh --allow-newer urllib3 # let a security fix newer than 7 days in
#
# Only releases at least 7 days old are locked (the house package-age floor).
# --allow-newer PACKAGE lifts that floor for one package, for a verified
# security fix; it can be given more than once. Say in the commit which
# advisory it is for.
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
# Space-separated package names; split on purpose in lock().
newer=""
while [ $# -gt 0 ]; do
    case "$1" in
        --upgrade) upgrade="--upgrade" ;;
        --allow-newer)
            [ $# -ge 2 ] || { echo "--allow-newer needs a package name" >&2; exit 2; }
            newer="$newer $2"
            shift ;;
        *) echo "lock_requirements.sh: unknown argument: $1" >&2; exit 2 ;;
    esac
    shift
done

lock() {
    # $1 input, $2 output, then extra uv arguments.
    in="$1"; out="$2"; shift 2
    for p in $newer; do
        set -- "$@" --exclude-newer-package "$p=false"
    done
    if [ -n "$upgrade" ]; then set -- "$@" --upgrade; fi
    uv pip compile "$in" -o "$out" "$@" \
        --universal --python-version 3.12 --generate-hashes \
        --exclude-newer "7 days" --quiet \
        --custom-compile-command "sh Scripts/lock_requirements.sh"
}

lock requirements.in requirements.txt
lock requirements-dev.in requirements-dev.txt -c requirements.txt
echo "Locked requirements.txt and requirements-dev.txt. Run the tests, then commit all four files."
