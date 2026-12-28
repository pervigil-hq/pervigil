"""Tests for the Docker check. No real Docker is needed:

- most tests hand check_docker() a fake `get` function that answers with
  container details we wrote ourselves;
- the docker_get tests start a tiny HTTP server on a Unix socket in tmp_path,
  so the real connection code runs, just against our server instead of Docker's.
"""

import http.server
import json
import os
import socketserver
import sys
import threading

import pytest

from pervigil.checks import docker
from pervigil.checks.docker import (
    DockerError,
    check_docker,
    container_problem,
    docker_get,
    socket_from_docker_host,
    summarize,
)
from pervigil.result import Status


def info(name, status="running", health=None, policy="unless-stopped", exit_code=0, restarts=0):
    """Container details in the shape GET /containers/<id>/json returns (trimmed)."""
    state = {"Status": status, "ExitCode": exit_code}
    if health:
        state["Health"] = {"Status": health}
    return {
        "Id": name,
        "Name": f"/{name}",
        "State": state,
        "RestartCount": restarts,
        "HostConfig": {"RestartPolicy": {"Name": policy}},
    }


def fake_get(*containers):
    """A stand-in for docker_get that knows only the given containers."""
    by_id = {c["Id"]: c for c in containers}

    def get(socket_path, path):
        if path == "/containers/json?all=true":
            return [{"Id": c["Id"]} for c in containers]
        container_id = path.removeprefix("/containers/").removesuffix("/json")
        if container_id not in by_id:
            raise DockerError("no such container", status=404)
        return by_id[container_id]

    return get


@pytest.fixture
def sock(tmp_path):
    """A file standing in for the socket, for tests that use fake_get."""
    path = tmp_path / "docker.sock"
    path.touch()
    return path


# --- judging one container ---------------------------------------------------


@pytest.mark.parametrize(
    "details, status, reason",
    [
        (info("a"), Status.OK, None),
        (info("a", health="healthy"), Status.OK, None),
        (info("a", health="starting"), Status.OK, None),
        (info("a", health="unhealthy"), Status.CRIT, "unhealthy"),
        (info("a", status="restarting", restarts=7), Status.CRIT, "restarting (restarted 7 times)"),
        (info("a", status="paused"), Status.WARN, "paused"),
        (info("a", status="removing"), Status.OK, None),
        # stopped: only a problem if the restart policy says it should be running
        (info("a", status="exited", policy="no"), Status.OK, None),
        (info("a", status="exited", policy="on-failure", exit_code=0), Status.OK, None),
        (info("a", status="created", policy="no"), Status.OK, None),
    ],
)
def test_container_problem(details, status, reason):
    assert container_problem(details) == (status, reason)


@pytest.mark.parametrize("policy", ["always", "unless-stopped"])
def test_stopped_container_that_should_be_up_warns(policy):
    status, reason = container_problem(info("a", status="exited", policy=policy, exit_code=137))
    assert status == Status.WARN
    assert reason == f"not running (exit code 137), restart policy is {policy}"


def test_on_failure_container_that_gave_up_warns():
    details = info("a", status="exited", policy="on-failure", exit_code=1)
    assert container_problem(details) == (
        Status.WARN,
        "gave up restarting after failing (exit code 1)",
    )


def test_dead_container_warns_even_without_restart_policy():
    status, reason = container_problem(info("a", status="dead", policy="no"))
    assert status == Status.WARN
    assert reason.startswith("dead")


def test_unknown_state_is_unknown_not_ok():
    status, reason = container_problem(info("a", status="hibernating"))
    assert status == Status.UNKNOWN
    assert "hibernating" in reason


def test_missing_fields_dont_crash():
    # Older or odd Docker versions might leave fields out; we must not crash on that.
    assert container_problem({}) == (Status.UNKNOWN, "in a state Pervigil doesn't know: ''")
    assert container_problem({"State": {"Status": "exited"}}) == (Status.OK, None)


# --- the one summary result ---------------------------------------------------


def test_summary_all_fine():
    result = summarize(
        [info("web"), info("db", health="healthy"), info("job", "exited", policy="no")]
    )
    assert result.check == "docker"
    assert result.status == Status.OK
    assert result.value == 0
    assert result.detail == "2 of 3 running, no problems"


def test_summary_no_containers():
    result = summarize([])
    assert (result.status, result.detail) == (Status.OK, "no containers")


def test_summary_lists_problems_worst_first():
    result = summarize(
        [
            info("web"),
            info("cache", status="paused"),
            info("db", health="unhealthy"),
        ]
    )
    assert result.status == Status.CRIT
    assert result.value == 2
    assert result.detail == "2 of 3 need attention: db unhealthy; cache paused"


def test_summary_names_at_most_five():
    paused = [info(f"c{i}", status="paused") for i in range(7)]
    result = summarize(paused)
    assert result.detail.endswith("c4 paused; +2 more")


# --- the whole check, with a fake Docker --------------------------------------


def test_check_docker_end_to_end(sock):
    get = fake_get(info("jellyfin", health="healthy"), info("crafty", status="restarting"))
    [result] = check_docker(sock, get)
    assert result.status == Status.CRIT
    assert result.detail == "1 of 2 need attention: crafty restarting (restarted 0 times)"


def test_container_removed_between_questions_is_skipped(sock):
    get = fake_get(info("web"))

    def get_with_vanished(socket_path, path):
        if path == "/containers/json?all=true":
            return [{"Id": "web"}, {"Id": "gone"}]  # "gone" is listed but no longer exists
        return get(socket_path, path)

    [result] = check_docker(sock, get_with_vanished)
    assert (result.status, result.detail) == (Status.OK, "1 of 1 running, no problems")


def test_docker_error_becomes_unknown(sock):
    def broken(socket_path, path):
        raise DockerError("permission denied on /var/run/docker.sock")

    [result] = check_docker(sock, broken)
    assert result.status == Status.UNKNOWN
    assert result.value is None
    assert result.detail == "can't check containers: permission denied on /var/run/docker.sock"


# --- finding the socket, and skipping when Docker isn't installed -------------


def test_socket_from_docker_host():
    assert socket_from_docker_host(None) == docker.DEFAULT_SOCKET
    assert socket_from_docker_host("") == docker.DEFAULT_SOCKET
    path = socket_from_docker_host("unix:///run/user/1000/docker.sock")
    assert str(path) == "/run/user/1000/docker.sock"
    with pytest.raises(DockerError, match="isn't a local socket"):
        socket_from_docker_host("tcp://10.0.0.5:2375")


def test_no_docker_installed_gives_no_result(tmp_path, monkeypatch):
    monkeypatch.delenv("DOCKER_HOST", raising=False)
    monkeypatch.setattr(docker, "DEFAULT_SOCKET", tmp_path / "missing.sock")
    monkeypatch.setattr(docker, "DOCKERD", "no-such-program-pervigil-test")
    assert check_docker() == []


def test_docker_installed_but_socket_missing_is_unknown(tmp_path, monkeypatch):
    # The daemon program exists but its socket doesn't: Docker is probably stopped.
    monkeypatch.delenv("DOCKER_HOST", raising=False)
    monkeypatch.setattr(docker, "DEFAULT_SOCKET", tmp_path / "missing.sock")
    monkeypatch.setattr(docker, "DOCKERD", sys.executable)  # any program that exists will do
    [result] = check_docker()
    assert result.status == Status.UNKNOWN
    assert "can't reach Docker" in result.detail


def test_remote_docker_host_is_unknown(monkeypatch):
    monkeypatch.setenv("DOCKER_HOST", "tcp://10.0.0.5:2375")
    [result] = check_docker()
    assert result.status == Status.UNKNOWN
    assert "isn't a local socket" in result.detail


def test_docker_host_socket_that_is_missing_is_unknown_not_skipped(tmp_path, monkeypatch):
    # Someone set DOCKER_HOST on purpose, so a missing socket is worth reporting.
    monkeypatch.setenv("DOCKER_HOST", f"unix://{tmp_path}/missing.sock")
    monkeypatch.setattr(docker, "DOCKERD", "no-such-program-pervigil-test")
    [result] = check_docker()
    assert result.status == Status.UNKNOWN


# --- docker_get against a real (tiny) HTTP server on a Unix socket ------------


class FakeDockerHandler(http.server.BaseHTTPRequestHandler):
    routes: dict = {}  # path -> (HTTP status, body bytes)

    def do_GET(self):
        code, body = self.routes.get(self.path, (404, b'{"message": "not found"}'))
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass  # keep test output quiet


@pytest.fixture
def fake_docker(tmp_path):
    """Serve FakeDockerHandler.routes on a Unix socket; yields the socket path."""
    path = tmp_path / "d.sock"
    server = socketserver.UnixStreamServer(str(path), FakeDockerHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield path
    server.shutdown()
    server.server_close()


def test_docker_get_decodes_json(fake_docker):
    FakeDockerHandler.routes = {"/containers/json?all=true": (200, b'[{"Id": "abc"}]')}
    assert docker_get(fake_docker, "/containers/json?all=true") == [{"Id": "abc"}]


def test_docker_get_http_error_keeps_status(fake_docker):
    FakeDockerHandler.routes = {}
    with pytest.raises(DockerError) as caught:
        docker_get(fake_docker, "/containers/nope/json")
    assert caught.value.status == 404


def test_docker_get_bad_json(fake_docker):
    FakeDockerHandler.routes = {"/x": (200, b"not json")}
    with pytest.raises(DockerError, match="wasn't valid JSON"):
        docker_get(fake_docker, "/x")


def test_docker_get_missing_socket(tmp_path):
    with pytest.raises(DockerError, match="can't reach Docker"):
        docker_get(tmp_path / "missing.sock", "/x")


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file permissions")
def test_docker_get_permission_denied(fake_docker):
    fake_docker.chmod(0o000)  # like docker.sock for a user outside the docker group
    with pytest.raises(DockerError, match="permission denied"):
        docker_get(fake_docker, "/x")


def test_real_answer_shape_round_trip(fake_docker):
    # The fake server answers like Docker does; check_docker should read it end to end.
    details = info("web", health="unhealthy")
    FakeDockerHandler.routes = {
        "/containers/json?all=true": (200, json.dumps([{"Id": "web"}]).encode()),
        "/containers/web/json": (200, json.dumps(details).encode()),
    }
    [result] = check_docker(fake_docker)
    assert (result.status, result.detail) == (Status.CRIT, "1 of 1 need attention: web unhealthy")
