#!/usr/bin/env bash
set -euo pipefail
umask 077

if (( $# != 6 )); then
    printf 'Usage: %s <start|stop> <run-dir> <source-dir> <state-dir> <port> <python>\n' "$0" >&2
    exit 2
fi
action=$1
runner=$(realpath -e "$2")
source=$(realpath -e "$3")
state=$(realpath -m "$4")
port=$5
python=$6
python_exe=$(realpath -e "$python")
if [[ "$python" != /* || ! -x "$python" || ! "$port" =~ ^[0-9]{4,5}$ ]]; then
    printf 'Use an absolute Python executable and a nonprivileged port.\n' >&2
    exit 2
fi
if (( 10#$port < 1024 || 10#$port > 65535 )); then
    printf 'The port must be in the range 1024--65535.\n' >&2
    exit 2
fi
if [[ ! -f "$source/server/v2_mcp.py" || ! -f "$runner/secret/token-hashes.json" ]]; then
    printf 'Prepare the standalone source and token map before starting.\n' >&2
    exit 2
fi

mkdir -p "$runner/logs" "$state"
pid_file="$runner/logs/service-$port.pid"
exec 9>"$runner/logs/service-$port.lock"
flock -x 9

same_process() {
    local pid="$1"
    [[ "$pid" =~ ^[0-9]+$ && -r "/proc/$pid/cmdline" && -e "/proc/$pid/cwd" ]] &&
        [[ "$(readlink "/proc/$pid/cwd")" == "$source" ]] &&
        [[ "$(readlink "/proc/$pid/exe")" == "$python_exe" ]] &&
        tr '\000' '\n' < "/proc/$pid/cmdline" | grep -Fxq 'v2_mcp:app'
}

pid=
[[ ! -f "$pid_file" ]] || pid=$(cat "$pid_file")
case "$action" in
    start)
        if same_process "$pid"; then
            printf 'V2 already running as PID %s\n' "$pid"
            exit 0
        fi
        if [[ -n "$(ss -ltnH "sport = :$port")" ]]; then
            printf 'Another service already listens on the selected port.\n' >&2
            exit 1
        fi
        export PYTHONPATH="$source/scripts:$source/server"
        export COST_V2_MCP_TOKENS="$runner/secret/token-hashes.json"
        export COST_V2_MCP_HOSTS="127.0.0.1:$port,localhost:$port"
        export COST_V2_DATA_ROOT="$state/data" COST_V2_PLUGIN_ROOT="$state/plugins"
        export PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
        export MPLCONFIGDIR="$runner/matplotlib-cache"
        cd "$source"
        nohup "$python" -m uvicorn v2_mcp:app --host 127.0.0.1 --port "$port" \
            --no-access-log --no-server-header --log-config "$source/deploy/v2/logging.json" \
            >"$runner/logs/service-$port-$(date +%Y%m%d%H%M%S).log" 2>&1 < /dev/null 9>&- &
        pid=$!
        printf '%s\n' "$pid" > "$pid_file"
        for (( attempt=0; attempt<40; attempt++ )); do
            if curl --noproxy '*' --fail --silent --max-time 1 "http://127.0.0.1:$port/api/health"; then
                printf '\nV2 running as PID %s\n' "$pid"
                exit 0
            fi
            kill -0 "$pid" 2>/dev/null || break
            sleep 0.25
        done
        printf 'V2 startup failed. See the service log.\n' >&2
        exit 1
        ;;
    stop)
        if ! same_process "$pid"; then
            printf 'The recorded PID does not match this V2 instance.\n' >&2
            exit 1
        fi
        kill -TERM "$pid"
        for (( attempt=0; attempt<60; attempt++ )); do
            if ! same_process "$pid"; then
                printf 'V2 PID %s stopped\n' "$pid"
                exit 0
            fi
            sleep 0.25
        done
        printf 'V2 shutdown timed out. See the service log.\n' >&2
        exit 1
        ;;
    *)
        printf 'Choose start or stop.\n' >&2
        exit 2
        ;;
esac
