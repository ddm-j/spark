#!/bin/bash
# Run the test suite under the cluster's interpreter (Python 2.7.5, CentOS 7
# container) and, if available, under Python 3.
#
#   tests/run_tests.sh            # both
#   tests/run_tests.sh py2        # CentOS 7 / Python 2.7.5 only
#   tests/run_tests.sh local      # whatever `python` is on this machine
#                                 # (use this on the cluster head node)
#   tests/run_tests.sh tui        # headless TUI tests in tmux, with the TUI
#                                 # under Python 2.7.5 (container) and Python 3
#
# The TUI tests need tmux on this machine; without it they are skipped.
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

run_tui_py2() {
    # tmux runs here; the pane runs spark in a CentOS 7 container that sees
    # the repository and /tmp at the same paths (so job files agree)
    command -v tmux >/dev/null || { echo "tmux not installed: TUI tests skipped" >&2; return 0; }
    local name="spark-tui-$$"
    docker run -d --rm --name "$name" -v "$PWD:$PWD" -v /tmp:/tmp -w "$PWD" \
        centos:7 sleep 3600 >/dev/null
    trap 'docker rm -f "'"$name"'" >/dev/null 2>&1' RETURN
    SPARK_TUI_DOCKER="$name" python3 -m unittest tests.test_tui
}

case "${1:-all}" in
    tui) run_tui_py2; python3 -m unittest tests.test_tui ;;
    py2) shift; run_py2 "$@" ;;
    local) shift; python -m unittest discover -s tests -t . "$@" ;;
    all)
        run_py2
        if command -v python3 >/dev/null; then
            python3 -m unittest discover -s tests -t .
            run_tui_py2
        fi
        ;;
    *) echo "usage: $0 [all|py2|local|tui]" >&2; exit 2 ;;
esac
