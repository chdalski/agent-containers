# Sidecars

Containers beside the dev container that run WITHOUT gVisor (crun). The dev
container reaches them only over the network; it has no container API, so
nothing in it can start containers outside gVisor.

## One folder per sidecar

Sidecars belong to a box, not to this repository: `<box>/sidecars/<name>/`
holds `<name>.container`, a Quadlet unit (see `podman-systemd.unit(5)`),
plus any files the sidecar needs (seeds, config).
`templates/postgres/sidecars/postgres/` shows the pattern.

- A sidecar runs when named in `SIDECARS` in `.env`, e.g.
  `SIDECARS=postgres`. SSH access is not a sidecar: the host's jump host
  (platform/jump/) provides it.
- agent-containers installs the file as
  `agent-containers-<box>-<name>.container` next to the box's other units and
  fills in these values; other text stays as written:

| Value | Content |
|---|---|
| `${BOX_NAME}` | the box name, e.g. for `ContainerName=agent-containers-${BOX_NAME}-<name>` |
| `${BOX_DIR}` | the box directory, for files of the sidecar: `Volume=${BOX_DIR}/sidecars/<name>/seed.sql:…` (relative paths would point into the unit directory) |
| `${SERVICES_NETWORK}` | the box's internal network unit, for `Network=` |

- `NetworkAlias=` sets the name dev uses, e.g. `postgres`.
- With a `HealthCmd=` and `Notify=healthy`, dev starts only after the sidecar
  is healthy. Without them dev starts once the container runs.
- dev wants the sidecars (`Wants=`), so restarting a sidecar leaves dev
  running.
- Leave out `[Install]`: dev pulls its sidecars in, also at login.
- agent-containers pulls the image of every `Image=` line before it starts
  the units.

## Networks

Created per box from `platform/dev/`:

| Network | Name | Who | Internet |
|---|---|---|---|
| egress | `agent-containers-<box>-egress` | dev | yes |
| services | `agent-containers-<box>-services` | dev, sidecars of the box | no (internal) |

Sidecars join `services` only (`Network=${SERVICES_NETWORK}`), so they reach
nothing outside.
