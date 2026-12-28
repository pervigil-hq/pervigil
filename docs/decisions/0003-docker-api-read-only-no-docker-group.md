# 0003. Read Docker through its API, with GET only, and never ask for the docker group

- **Status:** Accepted
- **Date:** 2026-12-28

## Context
The Docker check needs each container's state, health and restart policy. Docker offers two ways to get them: the `docker` command (`docker ps`, `docker inspect`), or the Docker Engine API, which is HTTP and JSON over the socket `/var/run/docker.sock`.

Both go through the same socket, and the socket is only open to root and the `docker` group. **Being in the docker group is as powerful as being root:** anyone in it can start a container that mounts the host's `/` and change any file. Pervigil runs as a normal user, by design.

## Decision
- Pervigil talks to the **Docker Engine API directly** with `http.client` over the Unix socket, and sends **only GET requests** (questions, never commands).
- Pervigil **never asks** anyone to add its user to the docker group, and the installer won't do it. If the user running Pervigil already has access (common on homelabs), the check works. If not, the result is UNKNOWN with a clear message, and `[docker] enabled = false` turns the check off.
- If Docker isn't installed at all (no socket and no `dockerd` program), the check returns no result: there's nothing to report.

## Consequences
- Structured JSON with fixed field names: no parsing of text output that can change between Docker versions, and no need for the docker CLI to be installed.
- Works with rootless Docker through the standard `DOCKER_HOST=unix://...` setting.
- Pervigil's own code can't change containers, but the access it is given (if any) could. That is the user's choice, and the README says plainly what it means.
- About 40 lines of connection code that a library would hide. That's accepted (see 0002), and it is tested against a small fake server.

## Alternatives considered
- **Run `docker ps` / `docker inspect`:** simpler to read, but needs the CLI installed, and its text format is less stable than the API's JSON. Rejected.
- **A read-only socket proxy** (for example docker-socket-proxy, which only allows GET): safer access for a non-docker-group user, but another container to install and trust. Left to the user; Pervigil works with one through `DOCKER_HOST` only if it is a Unix socket.
- **Run Pervigil as root, or add it to the docker group in the installer:** breaks the "normal user" promise. Rejected.
