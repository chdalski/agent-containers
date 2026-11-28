# Sidecars

Containers beside the dev container that run WITHOUT gVisor (crun).
agent-containers starts them through their own Podman service,
before the dev container. The dev container reaches them only over the
network; it has no container API, so nothing in it can start containers
outside gVisor.

## One folder per sidecar

Sidecars belong to a box, not to this repository: `<box>/sidecars/<name>/`
holds `compose.yaml` plus any files the sidecar needs (Dockerfile, seeds,
config). `template/sidecars/example/` shows the pattern. agent-containers loads
each folder through Compose `include`, so relative paths in a sidecar's
compose.yaml resolve against its own folder.

- A sidecar runs when named in `SIDECARS` in `.env`, e.g.
  `SIDECARS=example`. SSH access is not a sidecar: the host's jump host
  (platform/jump/) provides it.

## Networks

Created per box by agent-containers; declare them `external: true` with
these names (`BOX_NAME` is set by agent-containers):

| Network | Name | Who | Internet |
|---|---|---|---|
| egress | `${BOX_NAME}-egress` | dev | yes |
| services | `${BOX_NAME}-services` | dev, sidecars of the box | no (internal) |

Sidecars join `services` only, so they reach nothing outside.

## oom_score_adj: 200 in every sidecar

docker compose sends `OomScoreAdj: 0`. Rootless Podman starts the container
at 200 anyway but runs each exec at 0, which crun 1.31 refuses ("write to
/proc/self/oom_score_adj: Permission denied"). Healthchecks are execs, so
they all fail and `up --wait` reports the sidecar unhealthy. Podman issue
#30245, fixed in PR 30243; drop the setting once the installed Podman has
the fix.
