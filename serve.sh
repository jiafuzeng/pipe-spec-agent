#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
RUN_DIR="$ROOT/logs/services"
PYTHON="$ROOT/.venv/bin/python"
VITE="$ROOT/frontend/node_modules/vite/bin/vite.js"
SERVICES=(mcp api frontend)
SERVE_FRONTEND_EXPLICIT="${SERVE_FRONTEND+1}"
SERVE_FRONTEND="${SERVE_FRONTEND:-1}"

case "${1:-}" in
    start|stop|restart|status|deploy) ;;
    *) echo "用法: bash serve.sh {start|stop|restart|status} 或 bash serve.sh deploy <IP或域名>" >&2; exit 2 ;;
esac

mkdir -p "$RUN_DIR"
if ! mkdir "$RUN_DIR/.lock" 2>/dev/null; then
    echo "另一个服务管理命令正在运行，锁目录: $RUN_DIR/.lock" >&2
    exit 1
fi
trap 'rmdir "$RUN_DIR/.lock"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

identity() {
    ps -p "$1" -o lstart= -o args=
}

managed_pid() {
    local file="$RUN_DIR/$1.pid" pid saved current state
    [[ -f "$file" ]] || return 1
    { IFS= read -r pid && IFS= read -r saved; } < "$file" || return 1
    [[ "$pid" =~ ^[1-9][0-9]*$ ]] || return 1
    current="$(identity "$pid")" || return 1
    [[ "$current" == "$saved" ]] || return 1
    state="$(ps -p "$pid" -o stat=)" || return 1
    [[ "$state" != *Z* ]] || return 1
    printf '%s\n' "$pid"
}

service_port() {
    case "$1" in
        mcp) echo 8001 ;;
        api) echo 8000 ;;
        frontend) echo 5173 ;;
        *) return 1 ;;
    esac
}

listener_pids() {
    local port="$1" pid
    if command -v lsof >/dev/null; then
        lsof -nP -tiTCP:"$port" -sTCP:LISTEN 2>/dev/null | while IFS= read -r pid; do
            [[ "$pid" =~ ^[1-9][0-9]*$ ]] && echo "$pid"
        done
    elif command -v ss >/dev/null; then
        ss -H -ltnp "sport = :$port" 2>/dev/null |
            grep -oE 'pid=[1-9][0-9]*' |
            cut -d= -f2 |
            sort -u |
            while IFS= read -r pid; do
                [[ "$pid" =~ ^[1-9][0-9]*$ ]] && echo "$pid"
            done
    else
        return 1
    fi
}

service_signature() {
    case "$1" in
        mcp) echo pipe_assessment_mcp ;;
        api) echo 'uvicorn main:app' ;;
        frontend) echo vite ;;
        *) return 1 ;;
    esac
}

# 已通过 deploy 配置过 Nginx 站点时，前端由 API 提供 frontend/dist 静态文件。
nginx_serves_site() {
    [[ -e /etc/nginx/sites-enabled/pipe-spec-agent || -e /etc/nginx/conf.d/pipe-spec-agent.conf ]]
}

kill_port_listeners() {
    local port="$1" signature="$2" signal="$3" pid leader leader_args own_pgid
    own_pgid="$(ps -p $$ -o pgid= 2>/dev/null | tr -d ' ')"
    for pid in $(listener_pids "$port" || true); do
        leader="$(ps -p "$pid" -o pgid= 2>/dev/null | tr -d ' ')"
        leader_args=""
        if [[ "$leader" =~ ^[1-9][0-9]*$ ]]; then
            leader_args="$(ps -p "$leader" -o args= 2>/dev/null || true)"
        fi
        if [[ -n "$leader_args" && "$leader" != "$own_pgid" && "$leader_args" == *"$signature"* ]]; then
            # 连同进程组一起终止，覆盖 uvicorn reloader 这类会重新拉起子进程的父进程。
            kill "-$signal" -- "-$leader" 2>/dev/null || true
        else
            kill "-$signal" "$pid" 2>/dev/null || true
        fi
    done
    return 0
}

stop_service() {
    local service="$1" pid attempt port signature
    if pid="$(managed_pid "$service")"; then
        kill -TERM "$pid" 2>/dev/null || true
        for ((attempt=0; attempt<100; attempt++)); do
            managed_pid "$service" >/dev/null || break
            sleep 0.1
        done
        if managed_pid "$service" >/dev/null; then
            echo "$service 未在 10 秒内退出，PID $pid" >&2
            return 1
        fi
        echo "$service 已停止"
    fi
    rm -f "$RUN_DIR/$service.pid"
    # 未记录到 pid 时（例如服务由 IDE 或其他方式启动），按监听端口兜底清理。
    port="$(service_port "$service")" || return 0
    signature="$(service_signature "$service")" || return 0
    [[ -n "$(listener_pids "$port" || true)" ]] || return 0
    kill_port_listeners "$port" "$signature" TERM
    for ((attempt=0; attempt<50; attempt++)); do
        [[ -z "$(listener_pids "$port" || true)" ]] && break
        sleep 0.1
    done
    if [[ -n "$(listener_pids "$port" || true)" ]]; then
        kill_port_listeners "$port" "$signature" KILL
        sleep 0.2
    fi
    echo "$service 已停止（端口 ${port}）"
}

start_service() {
    local service="$1" url="$2" dir="$3" match="$4" pid signature attempt
    shift 4
    if pid="$(managed_pid "$service")"; then
        echo "$service 已运行，PID $pid"
        return 0
    fi
    rm -f "$RUN_DIR/$service.pid"
    if curl -sS --max-time 1 "$url" >/dev/null 2>&1; then
        echo "$service 的地址已被其他进程使用: $url" >&2
        return 1
    fi
    (
        cd "$dir"
        exec nohup "$@"
    ) </dev/null >>"$RUN_DIR/$service.log" 2>&1 &
    pid=$!
    # Let nohup replace the launcher before recording the command identity.
    for ((attempt=0; attempt<50; attempt++)); do
        signature="$(identity "$pid")" || break
        if [[ "$signature" == *"$match"* && "$signature" != *nohup* ]]; then
            printf '%s\n%s\n' "$pid" "$signature" > "$RUN_DIR/$service.pid"
            break
        fi
        sleep 0.1
    done
    if [[ -f "$RUN_DIR/$service.pid" ]]; then
        STARTED+=("$service")
        for ((attempt=0; attempt<60; attempt++)); do
            managed_pid "$service" >/dev/null || break
            if curl -fsS --max-time 1 "$url" >/dev/null 2>&1; then
                # Recheck after readiness so an unrelated listener cannot mask an exited process.
                sleep 0.2
                if managed_pid "$service" >/dev/null; then
                    echo "$service 已启动，PID $pid"
                    return 0
                fi
                break
            fi
            sleep 0.5
        done
    else
        kill -TERM "$pid" 2>/dev/null || true
    fi
    echo "$service 启动失败，查看 $RUN_DIR/$service.log" >&2
    return 1
}

configure_nginx() (
    set -e
    local host="$1" site link="" loaded active staged previous had_site=0 added_link=0 changed=0 valid=0
    active="$(nginx -T)" || return 1
    if grep -Eq '^[[:space:]]*include[[:space:]]+(/etc/nginx/)?sites-enabled/\*[[:space:]]*;' <<< "$active"; then
        site=/etc/nginx/sites-available/pipe-spec-agent
        link=/etc/nginx/sites-enabled/pipe-spec-agent
    elif grep -Eq '^[[:space:]]*include[[:space:]]+(/etc/nginx/)?conf.d/\*\.conf[[:space:]]*;' <<< "$active"; then
        site=/etc/nginx/conf.d/pipe-spec-agent.conf
    else
        echo "Nginx 未包含 sites-enabled/* 或 conf.d/*.conf，请检查 nginx -T。" >&2
        return 1
    fi
    loaded="${link:-$site}"
    if [[ -e "$link" || -L "$link" ]]; then
        [[ -L "$link" && "$(readlink "$link")" == "$site" ]] || {
            echo "Nginx 站点入口已存在且指向其他配置: $link" >&2
            return 1
        }
    fi

    staged="$(mktemp -d "$RUN_DIR/nginx.XXXXXX")" || return 1
    previous="$staged/previous.conf"
    # The parent owns the service lock.
    trap '
        if [[ "$valid" == 0 && "$changed" == 1 ]]; then
            if [[ "$had_site" == 1 ]]; then install -m 644 "$previous" "$site"; else rm -f "$site"; fi
            if [[ "$added_link" == 1 ]]; then rm -f "$link"; fi
        fi
        rm -f "$staged/site.conf" "$staged/check.log" "$previous"
        rmdir "$staged"
    ' EXIT
    if [[ -e "$site" ]]; then
        cp "$site" "$previous" || return 1
        had_site=1
    fi
    sed "s/pipe-spec\.example\.com/$host/" "$ROOT/deploy/nginx.conf" > "$staged/site.conf" || return 1
    changed=1
    install -m 644 "$staged/site.conf" "$site" || return 1
    if [[ -n "$link" && ! -L "$link" ]]; then
        ln -s "$site" "$link" || return 1
        added_link=1
    fi
    active="$(nginx -T 2>"$staged/check.log")" || {
        cat "$staged/check.log" >&2
        return 1
    }
    if ! grep -Fxq "# configuration file $loaded:" <<< "$active"; then
        echo "站点配置未被 Nginx 加载: $loaded" >&2
        return 1
    fi
    if grep -Fq "conflicting server name \"$host\"" "$staged/check.log"; then
        cat "$staged/check.log" >&2
        return 1
    fi
    systemctl enable --now nginx && systemctl reload nginx || return 1
    valid=1
)

if [[ "$1" != status ]] && ! identity "$$" >/dev/null 2>&1; then
    echo "当前环境无法读取进程信息，不能安全管理服务。" >&2
    exit 1
fi

case "$1" in
    start|restart|deploy)
        [[ -x "$PYTHON" ]] || {
            echo "请先创建 .venv 并安装 Python 依赖。" >&2
            exit 1
        }
        if [[ "$1" == deploy ]]; then
            host="${2:-}"
            [[ "$host" =~ ^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$ ]] || {
                echo "请提供浏览器实际访问的 IPv4 地址或域名。" >&2
                exit 2
            }
            [[ "$EUID" == 0 ]] || { echo "部署 Nginx 站点需要 root。" >&2; exit 1; }
            for program in npm nginx systemctl curl; do
                command -v "$program" >/dev/null || { echo "缺少命令: $program" >&2; exit 1; }
            done
            SERVE_FRONTEND=0
            npm --prefix "$ROOT/frontend" ci --include=dev --include=optional
            npm --prefix "$ROOT/frontend" run build
        fi
        # restart 默认沿用已部署的静态前端（未显式设置 SERVE_FRONTEND 时）。
        if [[ "$1" == restart && "$SERVE_FRONTEND_EXPLICIT" != 1 ]] && nginx_serves_site; then
            SERVE_FRONTEND=0
        fi
        # 每次启动前先停止已有进程，确保重启后运行最新的代码。
        for service in frontend api mcp; do
            stop_service "$service"
        done
        # restart 时重新构建前端产物，使前端改动生效。
        if [[ "$1" == restart && "$SERVE_FRONTEND" == 0 ]]; then
            command -v npm >/dev/null || { echo "缺少命令: npm" >&2; exit 1; }
            [[ -d "$ROOT/frontend/node_modules" ]] ||
                npm --prefix "$ROOT/frontend" ci --include=dev --include=optional
            npm --prefix "$ROOT/frontend" run build
        fi
        if [[ "$SERVE_FRONTEND" == 0 ]]; then
            export FRONTEND_DIST_DIR="$ROOT/frontend/dist"
            [[ -f "$FRONTEND_DIST_DIR/index.html" ]] || {
                echo "缺少前端构建产物，请执行 npm --prefix frontend run build。" >&2
                exit 1
            }
        else
            [[ -f "$VITE" ]] && command -v node >/dev/null || {
                echo "请先安装 Node.js 并在 frontend 下执行 npm ci。" >&2
                exit 1
            }
        fi
        command -v curl >/dev/null
        export MCP_HOST=127.0.0.1 MCP_PORT=8001 MCP_URL=http://127.0.0.1:8001/mcp
        export API_UPSTREAM=http://127.0.0.1:8000
        STARTED=()
        if start_service mcp http://127.0.0.1:8001/health "$ROOT" pipe_assessment_mcp "$PYTHON" -m pipe_assessment_mcp &&
           start_service api http://127.0.0.1:8000/health "$ROOT" uvicorn "$PYTHON" -m uvicorn main:app --host 127.0.0.1 --port 8000 &&
           { [[ "$SERVE_FRONTEND" == 0 ]] ||
             start_service frontend http://127.0.0.1:5173/ "$ROOT/frontend" vite "$(command -v node)" "$VITE" --host 127.0.0.1; } &&
           { [[ "$1" != deploy ]] || configure_nginx "$host"; }; then
            if [[ "$1" == deploy ]]; then
                for endpoint in / /api/v1/sessions; do
                    if ! http_status="$(curl -sS --max-time 5 -o /dev/null -w '%{http_code}' \
                        -H "Host: $host" "http://127.0.0.1$endpoint")" || [[ "$http_status" != 200 ]]; then
                        echo "Nginx 检查失败: GET $endpoint 返回 HTTP ${http_status:-000}（Host: ${host}）。" >&2
                        exit 1
                    fi
                done
                echo "部署完成: http://$host/"
                exit 0
            fi
            if [[ "$SERVE_FRONTEND" == 0 ]]; then
                echo "MCP 与 API 已就绪，前端从项目内的 frontend/dist 提供。"
            else
                echo "前端: http://127.0.0.1:5173"
            fi
        else
            for ((index=${#STARTED[@]}-1; index>=0; index--)); do
                stop_service "${STARTED[index]}" || true
            done
            exit 1
        fi
        ;;
    stop)
        result=0
        for service in frontend api mcp; do
            stop_service "$service" || result=1
        done
        exit "$result"
        ;;
    status)
        for service in "${SERVICES[@]}"; do
            if pid="$(managed_pid "$service")"; then
                echo "$service 运行中，PID $pid"
            else
                echo "$service 未运行或由其他方式启动"
            fi
        done
        ;;
esac
