"""Prepare the configured trace endpoint before the CLI enters the agent."""

from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import sys
import time
from urllib.parse import urlsplit

import httpx
from dotenv import dotenv_values

from .langfuse_stack import prepare_stack, project_keys
from .storage import locked
from .tracing import tracing_disabled


LOCAL_URL = "http://127.0.0.1:3000"
_LOOPBACK = {"localhost", "127.0.0.1", "::1"}
_KEYS = ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY")


def _ready(base_url):
    try:
        with httpx.Client(trust_env=False, timeout=2) as client:
            response = client.get(base_url + "/api/public/ready")
            if response.status_code != 200:
                return False
            info = response.json()
            return isinstance(info, dict) and info.get("status") == "OK" and bool(info.get("version"))
    except (httpx.HTTPError, ValueError):
        return False


def _start_compose(directory):
    # Compose reads its own .env. Provider credentials and same-named server settings
    # from the Agent's environment must not be substituted into its containers.
    keep = {"PATH", "HOME", "USER", "LOGNAME", "TMPDIR", "TEMP", "TMP", "USERPROFILE", "SYSTEMROOT",
            "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PATHEXT", "SSH_AUTH_SOCK", "COLIMA_HOME", "LIMA_HOME",
            "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"}
    env = {k: v for k, v in os.environ.items() if k.upper() in keep or k.startswith(("DOCKER_", "XDG_"))}

    def command(*args, timeout=20):
        try:
            return subprocess.run(args, cwd=directory, env=env, stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, errors="replace", timeout=timeout)
        except FileNotFoundError:
            raise RuntimeError(f"缺少 {args[0]}，请安装 Docker Compose 或使用 --no-trace。") from None
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"{' '.join(args[:2])} 超时，请检查本地 Docker 后重试。") from None

    context = command("docker", "context", "show").stdout.strip()
    endpoint = env.get("DOCKER_HOST")
    if not endpoint or env.get("DOCKER_CONTEXT"):
        endpoint = command("docker", "context", "inspect", context, "--format",
                           "{{.Endpoints.docker.Host}}").stdout.strip()
    if not endpoint.startswith(("unix://", "npipe://")) and urlsplit(endpoint).hostname not in _LOOPBACK:
        raise RuntimeError("启动本地 Langfuse 需要本机 Docker context，请用 docker context ls 检查。")
    if command("docker", "info", "--format", "{{.ServerVersion}}").returncode:
        if sys.platform == "darwin" and (context == "colima" or context.startswith("colima-")) and (
                not env.get("DOCKER_HOST") or env.get("DOCKER_CONTEXT")):
            args = ["colima", "start"]
            if context != "colima":
                args += ["--profile", context.removeprefix("colima-")]
            if command(*args, timeout=300).returncode:
                raise RuntimeError("Colima 启动失败，请检查 colima status 后重试。")
        else:
            raise RuntimeError("本机 Docker daemon 未就绪，请启动 Docker 后重试，或使用 --no-trace。")
    if command("docker", "compose", "up", "-d", timeout=900).returncode:
        raise RuntimeError(f"Langfuse 启动失败，请在 {directory} 运行 docker compose up -d 查看原因。")


def _local_settings(base_url):
    directory = Path(os.environ.get("LANGFUSE_COMPOSE_DIR") or Path.home() / ".local/share/ozon-langfuse").expanduser()
    have_keys = all(os.getenv(k) for k in _KEYS)
    ready = _ready(base_url)
    if ready and have_keys:
        return {}
    known_url = dotenv_values(directory / ".env", interpolate=False).get("NEXTAUTH_URL")
    if known_url:
        def local_address(url):
            parts = urlsplit(url)
            host = "loopback" if parts.hostname in _LOOPBACK else parts.hostname
            return parts.scheme, host, parts.port or (443 if parts.scheme == "https" else 80), parts.path.rstrip("/")
        if local_address(known_url) != local_address(base_url):
            raise ValueError("本机 Langfuse 的地址与 Compose 配置不同，请核对 LANGFUSE_BASE_URL 或 LANGFUSE_COMPOSE_DIR。")
    if ready:
        keys = project_keys(directory)
    else:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with locked(directory / ".agent-langfuse.lock", wait=True):
            if _ready(base_url):
                keys = project_keys(directory)
            else:
                keys = prepare_stack(directory, base_url)
                print("正在启动本地 Langfuse…", file=sys.stderr, flush=True)
                _start_compose(directory)
                deadline = time.monotonic() + 180
                while not _ready(base_url):
                    if time.monotonic() >= deadline:
                        raise RuntimeError(f"Langfuse 尚未就绪，请在 {directory} 查看 docker compose logs。")
                    time.sleep(1)
    if not (have_keys or keys):
        raise ValueError("Langfuse 已就绪，请配置该项目的 LANGFUSE_PUBLIC_KEY 和 LANGFUSE_SECRET_KEY。")
    return {} if have_keys else keys


@contextmanager
def startup_tracing(flag):
    configured = os.getenv("LANGFUSE_TRACING_ENABLED", "").strip()
    has_keys = all(os.getenv(k) for k in _KEYS)
    enabled = flag if flag is not None else bool(configured or has_keys) and not tracing_disabled()
    changes = {}
    if flag is not None:
        changes["LANGFUSE_TRACING_ENABLED"] = "true" if flag else "false"
    if enabled:
        base_url = (os.getenv("LANGFUSE_BASE_URL") or os.getenv("LANGFUSE_HOST") or
                    ("" if has_keys else LOCAL_URL)).rstrip("/")
        address = urlsplit(base_url)
        if address.hostname in _LOOPBACK:
            if address.scheme not in {"http", "https"} or address.username is not None or address.password is not None or address.query or address.fragment:
                raise ValueError("本地 LANGFUSE_BASE_URL 需要填写 HTTP 或 HTTPS 服务根地址。")
            changes.update(_local_settings(base_url), LANGFUSE_BASE_URL=base_url)
        elif not has_keys:
            raise ValueError("远程追踪需要 LANGFUSE_PUBLIC_KEY 和 LANGFUSE_SECRET_KEY。")
    previous = {k: os.environ.get(k) for k in changes}
    try:
        os.environ.update(changes)
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
