# Sidecars

Containers beside the sandbox that run WITHOUT gVisor (crun). The sandbox
reaches them only over the network; it has no container API, so nothing in
it can start containers outside gVisor.

## One folder per sidecar

Sidecars belong to a box, not to this repository: `<box>/sidecars/<name>/`
holds `<name>.container`, a Quadlet unit (see `podman-systemd.unit(5)`),
plus any files the sidecar needs (seeds, config).
`templates/box/postgres/sidecars/postgres/` shows the pattern;
`templates/sidecars/` holds sidecars to add to a box by hand.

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
| `${EGRESS_NETWORK}` | the box's network to the outside, for a sidecar that must leave the box (see below) |

- `NetworkAlias=` sets the name the sandbox uses, e.g. `postgres`.
- With a `HealthCmd=` and `Notify=healthy`, the sandbox starts only after the
  sidecar is healthy. Without them it starts once the container runs.
- The sandbox wants the sidecars (`Wants=`), so restarting a sidecar leaves
  the sandbox running.
- Leave out `[Install]`: the sandbox pulls its sidecars in, also at login.
- agent-containers pulls the image of every `Image=` line before it starts
  the units.

## Networks

Created per box from `platform/box/`:

| Network | Name | Who | Internet |
|---|---|---|---|
| outbound | `agent-containers-<box>-outbound` | sandbox, init container, gateway | through the gateway only: no private ranges |
| egress | `agent-containers-<box>-egress` | gateway, egress proxy | yes |
| services | `agent-containers-<box>-services` | sandbox, sidecars of the box | no (internal) |

Sidecars join `services` only (`Network=${SERVICES_NETWORK}`), so they reach
nothing outside. The exception is a sidecar whose job is to go out for the
sandbox, such as the egress proxy in `egress-proxy/` (turned on by a box's
`egress.toml`, not by `SIDECARS`) and the gateway in `platform/gateway/`
(in every box): it joins `egress` too. Give that to no other sidecar: whatever the sandbox
can make it do, it can then do outside.
