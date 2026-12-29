"""Docker check: are the containers running the way they are meant to?

One result, "docker", that names every container needing attention. If Docker
isn't installed there is nothing to check, and the check returns no result at all.

What counts as a problem
------------------------
- restarting           CRIT  it keeps crashing and Docker keeps restarting it
- running, unhealthy   CRIT  its own health check says the service is broken
- paused               WARN  someone froze it; it isn't serving anything
- stopped, but its restart policy says it should be running   WARN
- anything else (running, or stopped with no restart policy)   fine

A stopped container is only a problem if its restart policy ("always",
"unless-stopped", or "on-failure" after an error) says it should be up. A
container with no policy was probably stopped on purpose, or is a one-off job.

Why a stopped container is WARN and not CRIT: Docker doesn't tell us whether it
crashed or someone ran `docker stop` on it. The exit code hints, but doesn't prove
it. Unhealthy and restarting, on the other hand, mean "broken right now".

How we ask Docker
-----------------
Docker answers questions over a local socket (a file, usually
/var/run/docker.sock) using plain HTTP and JSON: the "Docker Engine API". We talk
to it with Python's own http.client instead of running the `docker` command:
the JSON has fixed field names, so there is no text output to parse, and we
don't need the docker CLI to be installed.

Two questions per run:
  GET /containers/json?all=true    the list of containers, stopped ones included
  GET /containers/<id>/json        details for one container

The list leaves out the restart policy and restart count, so we ask for the
details of each container too. We only ever send GET requests: Pervigil reads,
it never changes anything.

Permissions: the socket belongs to root and the "docker" group. Membership of that
group is as powerful as root, so Pervigil never asks for it (see decision record
0003). If the user running Pervigil can't open the socket, the result is UNKNOWN;
set `enabled = false` under [docker] in the config to turn the check off.

Rootless Docker uses a socket in your own runtime folder. Docker's own tools find
it through the DOCKER_HOST setting (unix:///run/user/1000/docker.sock), and so
does Pervigil.
"""

import http.client
import json
import os
import shutil
import socket
from collections.abc import Callable
from pathlib import Path

from pervigil.result import Result, Status, severity

DEFAULT_SOCKET = Path("/var/run/docker.sock")
DOCKERD = "dockerd"  # the Docker daemon program: if it exists, Docker is installed
DOCKER_TIMEOUT = 10  # seconds per question; Docker normally answers in milliseconds
MAX_NAMED = 5  # name at most this many containers, then "+N more"

# Restart policies that mean "keep this container running".
ALWAYS_UP = {"always", "unless-stopped"}


class DockerError(Exception):
    """Docker couldn't be asked, or gave an answer we can't use.

    status is the HTTP status code when Docker did answer (404 = no such container).
    """

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class _UnixHTTPConnection(http.client.HTTPConnection):
    """http.client normally speaks HTTP over the network (TCP). Docker's socket is
    a Unix socket: a file on disk that programs connect to. The HTTP part is the same,
    so we only replace connect(), the step that opens the connection."""

    def __init__(self, socket_path: Path, timeout: float):
        # "localhost" only fills in the Host: line of the request; nothing goes over the network.
        super().__init__("localhost", timeout=timeout)
        self.socket_path = socket_path

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(str(self.socket_path))


def docker_get(socket_path: Path, path: str):
    """Send one GET request to Docker and return the decoded JSON answer.

    Raises DockerError for every way this can fail, so the check never crashes.
    """
    conn = _UnixHTTPConnection(socket_path, DOCKER_TIMEOUT)
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        body = response.read()
    except PermissionError:
        raise DockerError(
            f"permission denied on {socket_path} (only root and the 'docker' group can use it)"
        ) from None
    except (OSError, http.client.HTTPException) as e:
        # e.g. socket missing, connection refused (daemon stopped), timed out
        reason = getattr(e, "strerror", None) or str(e) or type(e).__name__
        raise DockerError(f"can't reach Docker at {socket_path}: {reason}") from None
    finally:
        conn.close()

    if response.status != 200:
        raise DockerError(f"Docker answered HTTP {response.status} for {path}", response.status)
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        raise DockerError(f"Docker's answer for {path} wasn't valid JSON") from None


def socket_from_docker_host(docker_host: str | None) -> Path:
    """Work out which socket to use from the DOCKER_HOST setting (None = not set)."""
    if not docker_host:
        return DEFAULT_SOCKET
    if docker_host.startswith("unix://"):
        return Path(docker_host.removeprefix("unix://"))
    # tcp:// and ssh:// mean another machine: out of scope, Pervigil checks this server.
    raise DockerError(f"DOCKER_HOST={docker_host} isn't a local socket (unix://...)")


def container_problem(info: dict) -> tuple[Status, str | None]:
    """Judge one container from its details. Returns (status, reason); reason is None if fine."""
    state = info.get("State") or {}
    status = state.get("Status", "")

    if status == "running":
        # Health only exists if the image or compose file defines a health check.
        health = (state.get("Health") or {}).get("Status")
        if health == "unhealthy":
            return Status.CRIT, "unhealthy"
        return Status.OK, None  # "healthy", "starting" or no health check

    if status == "restarting":
        return Status.CRIT, f"restarting (restarted {info.get('RestartCount', 0)} times)"

    if status == "paused":
        return Status.WARN, "paused"

    if status in ("exited", "created", "dead"):
        policy = ((info.get("HostConfig") or {}).get("RestartPolicy") or {}).get("Name") or "no"
        code = state.get("ExitCode", 0)
        if policy in ALWAYS_UP:
            return Status.WARN, f"not running (exit code {code}), restart policy is {policy}"
        if policy == "on-failure" and code != 0:
            return Status.WARN, f"gave up restarting after failing (exit code {code})"
        if status == "dead":
            return Status.WARN, "dead (Docker couldn't stop or remove it cleanly)"
        return Status.OK, None  # stopped on purpose, or a finished one-off job

    if status == "removing":
        return Status.OK, None  # on its way out

    return Status.UNKNOWN, f"in a state Pervigil doesn't know: {status!r}"


def summarize(infos: list[dict]) -> Result:
    """Turn the details of every container into the one "docker" result."""
    problems: list[tuple[Status, str]] = []
    running = 0
    for info in infos:
        status, reason = container_problem(info)
        if (info.get("State") or {}).get("Status") == "running":
            running += 1
        if reason is not None:
            name = info.get("Name", "?").lstrip("/")  # Docker names start with "/"
            problems.append((status, f"{name} {reason}"))

    if not infos:
        return Result("docker", Status.OK, 0, "no containers")
    if not problems:
        return Result("docker", Status.OK, 0, f"{running} of {len(infos)} running, no problems")

    # Worst first, so the most urgent container is the first one you read.
    problems.sort(key=lambda p: severity(p[0]), reverse=True)
    named = [text for _, text in problems[:MAX_NAMED]]
    if len(problems) > MAX_NAMED:
        named.append(f"+{len(problems) - MAX_NAMED} more")
    overall = problems[0][0]  # sorted worst first, so the first status is the worst
    detail = f"{len(problems)} of {len(infos)} need attention: " + "; ".join(named)
    return Result("docker", overall, len(problems), detail)


def list_containers(
    socket_path: Path | None = None,
    get: Callable[[Path, str], object] = docker_get,
) -> list[dict] | None:
    """Get the details of every container, stopped ones included.

    Returns None if Docker isn't installed; raises DockerError if it can't be asked.
    socket_path and get can be replaced in tests, so no real Docker is needed.
    """
    if socket_path is None:
        docker_host = os.environ.get("DOCKER_HOST")
        socket_path = socket_from_docker_host(docker_host)
        # No socket and no Docker program: Docker isn't installed.
        # No socket but Docker *is* installed: the daemon may be down, so we go on and
        # let the question below fail with a clear message.
        if not docker_host and not socket_path.exists() and shutil.which(DOCKERD) is None:
            return None

    infos = []
    for container in get(socket_path, "/containers/json?all=true"):
        try:
            infos.append(get(socket_path, f"/containers/{container['Id']}/json"))
        except DockerError as e:
            if e.status == 404:
                continue  # removed between our two questions: nothing to judge
            raise
    return infos


def check_docker(
    socket_path: Path | None = None,
    get: Callable[[Path, str], object] = docker_get,
) -> list[Result]:
    """Check every container. Returns [] when Docker isn't installed, else one Result."""
    try:
        infos = list_containers(socket_path, get)
    except DockerError as e:
        return [Result("docker", Status.UNKNOWN, None, f"can't check containers: {e}")]
    return [] if infos is None else [summarize(infos)]
