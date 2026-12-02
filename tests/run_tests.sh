#!/bin/bash
# Run the test suite under the cluster's interpreter (Python 2.7.5, CentOS 7
# container) and, if available, under Python 3.
#
#   tests/run_tests.sh            # both
#   tests/run_tests.sh py2        # CentOS 7 / Python 2.7.5 only
#   tests/run_tests.sh local      # whatever `python` is on this machine
#                                 # (use this on the cluster head node)
set -e
cd "$(dirname "$0")/.."

run_py2() {
    if ! docker info >/dev/null 2>&1; then
        echo "docker is not running (start it with: (dockerd >/tmp/dockerd.log 2>&1 &))" >&2
        exit 1
    fi
    docker run --rm -v "$PWD:/src" -w /src centos:7 \
        python -m unittest discover -s tests -t . "$@"
}

case "${1:-all}" in
    py2) shift; run_py2 "$@" ;;
    local) shift; python -m unittest discover -s tests -t . "$@" ;;
    all)
        run_py2
        if command -v python3 >/dev/null; then
            python3 -m unittest discover -s tests -t .
        fi
        ;;
    *) echo "usage: $0 [all|py2|local]" >&2; exit 2 ;;
esac
