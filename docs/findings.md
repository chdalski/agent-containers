# Findings

What we tested about the substrate: gVisor, rootless Podman, networking and
SSH. Each entry says what was tried, what happened, and what the setup does
because of it. The setup itself is described in [architecture.md](architecture.md).
Entries about Compose, `security_opt` and Compose projects describe the
setup before the boxes became Quadlet units; they stay as the reason for
that change.

Tested with Podman 6.2.0, crun 1.31, runsc release-20261207.4 (the release
`platform/gvisor.toml` pins), Docker
Compose 5.8 as Compose provider, OpenSSH 10.2 in the container, on Fedora 45
(kernel 7.3, cgroup v2, SELinux enforcing), rootless.

What the boxes rely on from these findings is tested again for every gVisor
release by the conformance tests (`conformance/`, `mise run conformance`);
the workarounds below that wait for upstream are there as expected
failures. The experiments named in the sections are the original
evidence.

## gVisor with rootless Podman

- **Works, with two adjustments.** runsc runs rootless under Podman as an
  OCI runtime ("Method 2" in the gVisor rootless guide).
- **SELinux:** with Podman's container label, runsc refuses to start
  ("SELinux is not supported"). → `security_opt: label=disable`; gVisor
  takes the role of SELinux.
- **cgroups:** without `--ignore-cgroups`, runsc fails to create the
  container (see [Resource limits](#resource-limits)). → a wrapper calls
  runsc with `--ignore-cgroups`.
- **Release format:** since 2026-07 gVisor ships as `gvisor.tar.zstd` with
  `runsc` and a `gvisor-bin/` directory that must stay next to it. The old
  URLs for `runsc` alone return 404.
- **`podman cp`** into a runsc container fails: its file system lives inside
  gVisor. → write files with `podman exec -i … sh -c 'cat > …'`.

## Choosing the runtime

- `runtime: runsc` in a compose file is ignored; the container runs on crun.
- `HostConfig.Runtime` over the Docker-compatible API is ignored as well
  (tested with `crun` and `runsc`; both ran on the service's default).
- → A Podman service starts all its containers with its default runtime.
  With Compose, a box needed a private service with runsc as default for
  `dev` and another with crun for the sidecars. agent-containers now runs
  boxes as Quadlet units, where plain `podman run --runtime` chooses the
  runtime per container (see [A box as Quadlet units](#a-box-as-quadlet-units)).
- A container stores its runtime as containers.conf gives it: a name
  (`runtime = "runsc"`) or a full path. A later plain `podman start` without
  that containers.conf resolves a name only through the user's own
  configuration; after a reboot every podman call then reports "OCI Runtime
  runsc is in use by a container, but is not available". With
  `runtime = "<path>/runsc-rootless"` the container stores the path (also
  when created through a Podman service and Compose) and a plain
  `podman start` runs it under gVisor again, with no registration.
- `podman stop` and `podman kill` mark a container as stopped by the user,
  so `podman start --all --filter should-start-on-boot=true` (the command of
  `podman-restart.service`) skips it under `restart: unless-stopped`. Killing
  conmon from outside leaves the state at "running" and does not imitate a
  reboot. Not tested: that command after a real reboot.
- A Podman service whose containers.conf no longer defines the name runsc
  cannot stop or replace a container that stored that name; `compose up
  --force-recreate` then fails and can leave the new container under a
  temporary name.
- `podman update --restart=…` on a running gVisor container stores the
  policy and does not restart it, but exits 125: Podman then runs `runsc
  update --resources`, which fails rootless ("cgroup cannot be nil"). On
  crun containers it exits 0. The Compose setup read the policy back; the
  Quadlet setup sets none in Podman: systemd restarts (`Restart=on-failure`).

## Publishing a port to a gVisor container

Can the host reach sshd in a runsc container through a published port?
Tested from the same machine, via `127.0.0.1` and via the LAN address:

| Network | gVisor network | `127.0.0.1` | LAN address |
|---|---|---|---|
| bridge | own netstack (default) | no | no |
| bridge | `network=host` | yes | yes |
| pasta | own netstack | no | yes |
| pasta `--no-splice` | own netstack | yes | yes |
| pasta | `network=host` | yes | yes |

- On a bridge network, `rootlessport` hands the connection over through the
  container's loopback, where gVisor's own netstack does not listen. pasta
  without `--no-splice` takes the same loopback path for connections from
  `127.0.0.1` (see gVisor issue #9398).
- `network=host` passes network syscalls to the host kernel, which gVisor
  documents as weaker isolation.
- A connection over the container network does reach the own netstack: a
  `socat` container with crun on the same bridge, publishing the port and
  forwarding to `dev:22`, worked from `127.0.0.1`.
- → No port on the sandbox. The jump host (crun) reaches it over the
  container network; gVisor keeps its own netstack.

## A gVisor container and its sidecars

Can a runsc container reach a crun container next to it, without a container
API?

| Setup | dev → sidecar | host → dev's sshd |
|---|---|---|
| bridge, own netstack | yes, by name | no |
| bridge, `network=host` | yes | yes |
| shared netns (`container:dev`), own netstack | no, via `127.0.0.1` | no |
| shared netns, `network=host` | yes, via `127.0.0.1` | yes |
| bridge, own netstack, plus forwarding over the container network | yes | yes |

- With its own netstack, gVisor has its own loopback; a shared network
  namespace does not share `127.0.0.1` with it.
- → Sidecars sit on a per-box bridge network and are reached by name.
- Outbound DNS and HTTPS work from the own netstack on a bridge network. An
  `internal` network has no route out: a sidecar on it could not resolve or
  reach the internet.

## Containers inside gVisor

- Docker in gVisor is documented, but needs `--net-raw`,
  `--allow-packet-socket-write` (sandboxed code may craft arbitrary
  packets), `--cap-add all` and a tmpfs for `/var/lib/docker`. Not
  documented for a rootless outer sandbox.
- Podman in gVisor works only with the host network and the vfs storage
  driver (gVisor issue #13944, open).
- A socket to a Podman outside gVisor lets the sandbox start any container
  outside gVisor, which bypasses it.
- → Test services run as sidecars that the sandbox reaches only over
  the network.

## Resource limits

### runsc and cgroups without root

Container with `--memory 512m --cpus 2`, then 900 MB allocated inside:

| Variant | Starts | Limit on the host | What the container sees | 900 MB |
|---|---|---|---|---|
| `--ignore-cgroups` | yes | none (`memory.max: max`) | all CPUs, all memory | allowed |
| fs cgroup driver | no: "systemd error: Access denied" (system bus) | – | – | – |
| `--systemd-cgroup` | no: same error | – | – | – |
| `--systemd-cgroup` with the user bus as system bus | no: permission denied on `/sys/fs/cgroup/cgroup.subtree_control` | – | – | – |

- runsc talks to the system's systemd instead of the user's, or enables
  controllers at the root of `/sys/fs/cgroup`; crun uses the subtree
  systemd delegates to the user (`cpu memory pids`). Retested with
  release-20261207.4: without `--ignore-cgroups` the start still fails.
- gVisor's own kernel makes up `/proc` and `/sys/fs/cgroup`; with
  `--ignore-cgroups` it knows no limit. The same limits under crun:
  `nproc` 2, `cpu.max` and `memory.max` visible.
- Upstream: the bug is [#11543](https://github.com/gvisor/gvisor/issues/11543);
  [PR #17702](https://github.com/google/gvisor/pull/17702) (open, not merged)
  uses the user's systemd and needs no flag. Since release-20261116.0 a BPF
  device filter also fails in a user namespace
  ([#18039](https://github.com/gvisor/gvisor/issues/18039), open); the PR
  skips it. With cgroups set up by runsc, the sandbox reports its memory
  limit (`MemTotal`), per #18039.

### Limits from the unit

A box with `MemoryMax=` and `CPUQuota=` in a drop-in for its sandbox
service (`[Service]`):

| Test | Result |
|---|---|
| where the sandbox runs | every process (conmon, `gvisor_sentry`, helpers) in the service's cgroup |
| `CPUQuota=200%`, 4 busy loops | 200 %, throttled |
| `MemoryMax=1G`, 1.5 GB allocated, host with zram swap | allowed: the rest goes to swap, the box gets slower |
| same with `MemorySwapMax=0` | the whole sandbox OOM-killed; `Restart=on-failure` starts it again within seconds |
| what the guest sees | 16 CPUs, all memory, whatever the limit |

- The service limits the sandbox from outside, without gVisor. Its tools
  size themselves to the host (e.g. 16 build jobs on 2 CPUs).
- A memory overrun without swap ends sshd, Orca's server and all agents
  at once; with swap allowed the box slows down instead.
- → The sandbox runs without limits (`--ignore-cgroups`), as long as gVisor
  cannot set up cgroups without root.
  Sidecars (crun) take limits from their unit as usual.

## User namespaces and bind mounts

| Variant (under gVisor) | Host file inside | Container user writes | New file on the host |
|---|---|---|---|
| default mapping | owned by root | no | – |
| `--userns=keep-id` | owned by uid 1000 | yes | host user |
| idmap mount (`:idmap`) | owned by root | no | – |

- keep-id works under gVisor, through Compose (`userns_mode: keep-id`) and
  through Quadlet (`UserNS=keep-id`).
- keep-id starts the container as uid 1000; sshd needs `user: "0"`.
- Root in the container is a subuid; what it creates in a bind mount is not
  the host user's.
- `podman inspect` shows `UsernsMode=private` although keep-id is in
  effect. → agent-containers checks the effect (`stat -c %u` on the
  workspace).
- Switching an existing box to keep-id changes who owns its volumes: sshd
  refused a host key not owned by root, and the user could not write its
  home. → such a box needs new volumes (`box remove`, then `box up`). New
  volumes get the right owners: the sandbox starts as root, so the host key
  is root's; the home copies its owner from the image (see the next
  section).

## Volumes

- A named volume copies the image's content and owner on its first mount
  (used for the home). Later image changes under that path stay hidden.
- After `down`, no container uses a box's volumes; `podman volume prune`
  (or `system prune --volumes`) deletes them. → the workspace is a bind
  mount. With Quadlet the same holds whenever a box is not running: its
  containers are removed when its units stop.

### A mount inside the home volume

Tested with `experiments/nested-mounts.sh`: the home volume at
`/home/box-user`, inside it a bind mount at `~/workspace` and a second named
volume at `~/.orca`. Rootless Podman with gVisor and with crun (keep-id),
rootful Docker for comparison.

| Inner mount | Podman, gVisor | Podman, crun | Docker, rootful |
|---|---|---|---|
| bind mount of a host directory | uid 1000 writes; new files belong to the host user | same | same (`--user 1000`) |
| new named volume, container starts as uid 1000 | uid 1000 writes | same | owned by root |
| new named volume, container starts as root (like the sandbox) | owned by root | same | owned by root |
| new named volume, the image has the directory owned by the box user | uid 1000 writes (copy-up) | not tested | not tested |

- Mounts inside a mounted volume work under gVisor. The home volume keeps
  only empty mount points; the data is in the inner mount.
- A bind mount takes its owner from the host, which keep-id maps to the box
  user, whoever the container starts as.
- A new named volume gets its owner when Podman creates it. Podman gives it
  the container's user only if the container starts as that user; the
  sandbox starts as root for sshd, so the volume is root's.
- → To give a new volume to the box user, create the directory in the image
  with that owner: the first mount copies the owner too (`Copy=true`, the
  default of a `.volume` unit). Docker documents the same copy-up.
- `UID=` of a `.volume` unit (`podman volume create --uid`) counts in
  Podman's own user namespace, where the host user is 0: `UID=0` gives the
  volume to the box user, `UID=1000` to uid 999 in the container. Works,
  but hard to read; the image's directory is clearer.
- Copy-up happens only for a new, empty volume; an existing volume keeps
  its owner.

### The repositories in a volume at /workspace/repos

Tested with `experiments/repos-volume.sh`: a new named volume at
`/workspace/repos`, outside the home, in an image on the base with
`/workspace` owned by root (755) and `/workspace/repos` by the box user;
mounted with keep-id the way init-workspace (uid 1000) and the sandbox
(root) would, in either order, then by the other.

| Case | Owner inside | box-user writes | Second container | git as box-user | `/workspace` itself |
|---|---|---|---|---|---|
| init-workspace first, gVisor | box-user | yes | sees the file | works | refused (file and directory) |
| sandbox first, gVisor | box-user | yes | sees the file | works | refused |
| sandbox first, image without `/workspace/repos` | root | no ("Permission denied") | – | – | refused |
| init-workspace first, crun | box-user | yes | sees the file | works | refused |

- **The image's directory makes the owner certain:** with it the volume
  is the box user's whoever mounts it first.
- **Without it, the order decides:** a volume first mounted as root is
  root's; Podman gave it to the box user at the next mount as uid 1000,
  while it was still empty (tried by hand). Too fragile to rely on.
- **A write outside the volume fails** with "Permission denied" instead
  of landing in the container's layer, where it would vanish with the
  container.
- **On the host** the files belong to you (uid 0 in Podman's namespace),
  under `~/.local/share/containers/storage/volumes/`.
- A volume is deleted by `podman volume prune` whenever no container uses
  it, that is whenever the box is not running.

## Compose with Podman

agent-containers used Compose until it moved to Quadlet; the arrows say what
the Compose setup did.

- **Healthchecks fail through Compose** with Podman 6.2.0 and crun 1.31.
  Compose sends `OomScoreAdj: 0`; rootless Podman starts the container at
  200 but runs each exec at 0, which crun 1.31 refuses ("write to
  `/proc/self/oom_score_adj`: Permission denied"). Healthchecks are execs:
  all fail with empty output, `up --wait` reports unhealthy. A
  `podman healthcheck run` from a shell succeeds, which hides the cause.
  Podman issue #30245, fixed in PR 30243. → every sidecar set
  `oom_score_adj: 200`. Without Compose it is not needed: a Quadlet sidecar
  with the same healthcheck became healthy with `OomScoreAdj` 0.
- **Builds:** docker compose builds in its own BuildKit container, which
  cannot see Podman's local images; a `FROM agent-containers-base` tried a
  registry. → agent-containers builds images with `podman build` (still
  so with Quadlet, `Pull=never`).
- **Networks:** Compose creates a network only if a service of the project
  uses it. → agent-containers creates the box networks itself.
- **Several `-f` files** resolve relative paths against the first file's
  directory; a file loaded with `include` keeps its own. → sidecars are
  loaded with `include`.
- A Postgres sidecar needs a healthcheck `start_period`: its first start
  runs `initdb`, which starts and stops a temporary server.

## Firewall

- `rootlessport` and pasta forward published ports in user space, so the
  host's firewalld zones apply to them.
- Rootful Docker forwards published ports past firewalld zones.
- **The sandbox reaches the LAN.** Measured from a sandbox (TCP connects
  through its `egress` network): the home router's web interface (80, 443;
  it answers) and DNS (53), and a service the host offers on all
  interfaces through a Docker bridge address of the host and through
  `host.containers.internal` (169.254.1.2). Not reached: the host's
  loopback-only services (also not through `host.containers.internal`)
  and, oddly, the host's own LAN address. pasta makes the connections
  from the host, so the LAN sees the host. → a gateway per box that drops
  private ranges (`platform/gateway/`).
- **Two ways out:** the sandbox had a default route through `egress` and
  another through the jump host's `ssh-access`; both reached the internet
  and the LAN. → the sandbox is no longer on `egress`, and `ssh-access`
  has `no_default_route`. Podman keeps an existing network as it was
  created (Quadlet creates it with `--ignore`), so the option takes effect
  only on a new one.
- **A gateway keeps the sandbox out of the LAN**
  (`experiments/gateway.sh`): the sandbox on a network with
  `no_default_route=true` and `--route 0.0.0.0/0,<gateway>`; the gateway an
  Alpine container (crun) with `NET_ADMIN` in its own namespace,
  forwarding, masquerade and an nftables rule that drops private ranges.
  - gVisor takes the network's route: the sandbox's only default route is
    the gateway. DNS, HTTPS to the internet work.
  - The router (web interface, DNS) and the host (through a Docker bridge
    address and `host.containers.internal`) are not reached; a control
    container without the gateway reaches all of them.
  - Root in the sandbox cannot get around it: a route over netlink and raw
    sockets are refused (no `NET_ADMIN`, no `NET_RAW`, Podman's default).
  - On an `--internal` network Podman's DNS answers no outside names, not
    even with `--dns` on the network; hence a normal network without its
    default route.
  - The gateway gets the default route to itself through the inner
    network too, and deletes it at its start.
  - Built into the platform and measured in a real box: the sandbox's
    only default route is its gateway; git and `gh` through the egress
    proxy and HTTPS to the internet work; router (80, 53), the host through
    a Docker bridge address and `host.containers.internal` are not reached.
    An exception in `gateway.toml` (the router's port 80) opened that port
    and no other. The init container prepares the home through the gateway.

## SSH

- **Per-source penalties:** behind `rootlessport`, every client reaches the
  jump host from the same address. OpenSSH's `PerSourcePenalties` locked all
  clients out after a few failed logins. → `PerSourcePenalties no` on the
  jump host.
- **Alpine sshd** (no PAM) refuses key logins for a locked account (`!` as
  password). → the jump user's password field is `*`.
- **SELinux and crun:** a bind-mounted file under the user's home was not
  readable in the crun jump host. → the mount uses `selinux: z`.
- **Forwarded ssh-agent:** the socket file of a dropped connection can stay
  behind and refuse connections, so a file test (`-S`) is not enough. →
  `ssh-agent-relink` tests with `ssh-add -l`.
- **OpenSSH 10** places forwarded ssh-agent sockets in `~/.ssh/agent/`.
- **Processes outlive the SSH connection** (tmux 3.6, runsc
  release-20261207.4, a throwaway minimal box through the jump host): a
  detached tmux session, a tmux session whose `ssh -tt` client was killed
  with SIGKILL, a `nohup` loop and a plain `&` loop all kept running after
  the connection ended; a new login listed both tmux sessions, attached
  to one (`xterm-256color`), and `tmux detach-client` ended that login
  cleanly. Not tested: a sandbox restart (it ends all of them). The
  conformance tests check this for every release a channel names
  (`conformance/test_box.py`).
- **Logins hanging before authentication** (seen once, after about four
  hours): the sandbox's sshd accepted the key and then never answered.
  Each login stayed as an `sshd-auth: box-user [net]` process after the
  client and the jump host had closed, and `LoginGraceTime` did not end
  it; `ps` showed a start time in the future for them. At ten,
  `MaxStartups` dropped every new login. Restarting the sandbox fixed it;
  the same agent and key logged in at once. Cause unknown (gVisor?). A
  connection held open before the login, as a test, was ended by
  `LoginGraceTime` as it should be, so the fault cannot be provoked that
  way. → the sandbox's health check counts sessions before the login that
  are older than 300 seconds (or start in the future); Podman kills an
  unhealthy sandbox (tested under gVisor: exit 137) and systemd starts it
  again.
- **Start time:** with `Notify=healthy`, systemd counted a start as done
  only after the first health check, which Podman runs one
  `HealthInterval` (30 s) after the start. → a startup check every 2
  seconds (`HealthStartupCmd=`); the proxy was ready after 1 s. The
  sandbox then took 24 s after a reboot and after a new image, 5.5 s on a
  later start: `update-ca-certificates` in its entrypoint runs at every
  start (the container is new each time, the CA is mounted at run time)
  and kept sshd from listening for 19 s cold, 3.7 s warm. Kept: it is
  the distribution's way to trust a CA (it also runs the hooks in
  `/etc/ca-certificates/update.d/`, e.g. for Java).

### Files over SSH through the jump host

`experiments/file-transfer.sh`: scp, sftp, rsync and sshfs from the host
to a running box (gVisor) through the jump host, with the host's
ssh-agent, as a workstation reaches it. The coding agent's part is played
by links planted in the box: to a box file, to a host path, to
`../host-only.txt` (a host file next to the mount point) and inside the
folder.

| Case | Result |
|---|---|
| SFTP subsystem | on: Ubuntu's `/etc/ssh/sshd_config` sets `Subsystem sftp /usr/lib/openssh/sftp-server`, `sshd.conf` leaves it |
| sftp batch, scp (SFTP protocol and `-O`) | put and get work; `sftp` starts in `/home/box-user`, a relative `scp` path lands there |
| 256 MiB with scp | 0.9 s put, 1.0 s get on the same host, same checksum |
| put | owned by `box-user`; `-p` keeps mode and mtime |
| get of a link in the box | the box's file (`/etc/hostname` gave the box's name); a link to a host path: "No such file" |
| put onto a link | writes through the link, inside the box; the link stays |
| `scp -r` of a folder with a link | the link arrives as a plain file with the box's content |
| rsync | missing in the base image (needed on both ends) |
| sshfs 3.7.6, default | mount, read, write work under SELinux enforcing; files show as the host user's; the relative link inside reads; absolute links and links with `..` give "Operation not permitted" (`contain_symlinks`, the default since sshfs 3.7.5) |
| sshfs `-o ro` | writes refused |
| sshfs `-o no_contain_symlinks` | the host resolves the links: `/etc/hostname` gave the host's name, the host path and `../host-only.txt` read the host file, and a write to `link-dotdot` overwrote it |
| sshfs `-o follow_symlinks` | the box resolves the links: the box's `/etc/hostname`; host paths do not exist |

- **SSH carries files without a mount:** scp and sftp work through the
  jump host with nothing set up; whoever may log in could read and write
  every file with a shell already.
- **Links resolve in the box** for scp, sftp and `sshfs -o
  follow_symlinks`: a planted link reaches only box files.
- **sshfs without `contain_symlinks` lets the box point at host files:**
  the host follows the link, so a program on the host that writes to a
  file of the mount (an editor saving) writes the host file the link
  names. The default of sshfs 3.7.5 and later refuses such links; older
  sshfs, or `no_contain_symlinks`, does not. `follow_symlinks` is safe
  against it as well.
- **A mount brings the agent's files to host programs:** git in a mounted
  repository runs what `.git/config` names (`core.fsmonitor`, hooks), as
  with the bind mount; `-o ro` does not stop that.
- Not tested: from another host over NetBird; Orca's own file transfer;
  sshfs through a dropped connection (reconnect).

## Remote access

A workstation reaching the jump host of another host.

- **mDNS:** `<host>.local` resolved and connected at home. In a company
  Wi-Fi the name did not resolve; mDNS needs multicast in one network
  segment, which that network does not pass. → a second way, an overlay.
- **NetBird 0.85** (cloud service, kernel WireGuard), both laptops in one
  group, one policy from the group to itself for TCP 2222, the `Default`
  policy off:
  - From the company Wi-Fi to the host at home: connected directly (P2P,
    not relayed); `ssh` to a box through the jump host works.
  - Port 22 of the host (its sshd) is refused over the overlay, 2222
    gets through: the policy filters.
  - Split tunnel: `wt0` carries only the account's overlay networks (here
    `100.84.0.0/16` and a `/64` from `fd98::/16`), and its resolver
    answers only `netbird.cloud` and the reverse zones (`Default Route:
    no` in `resolvectl`); the default route and other names stay as they
    were.
  - NetBird puts `wt0` into firewalld's `trusted` zone (it removes it
    again when it stops) and filters with its own nftables table, which
    drops what no policy allows. `netbird up --disable-firewall` turns
    both off, and with it every policy on that machine (NetBird's docs,
    "Disable Firewall Configuration").
  - Names: `<peer>.netbird.cloud`, answered by NetBird's resolver on the
    machine; they resolve to the IPv4 and an IPv6 overlay address. The
    jump host is published on IPv4 only. → `AddressFamily inet`.
  - A changed `HostName` (`.local` to the NetBird name) failed the host
    key check: OpenSSH stores the key under `[name]:port`. →
    `HostKeyAlias` with the alias.
  - A peer added by logging in expires after 24 hours (`netbird status`:
    `Session expires`) unless login expiration is off for it.
  - A peer stays idle until traffic comes (lazy connection); the first
    `ssh` connects it.

## Orca

- Orca reads `~/.ssh/config` at every connect (`ssh -G <alias>`) and takes
  `ForwardAgent` and `ProxyJump` from it. With `ProxyJump` it uses the
  system OpenSSH; otherwise its built-in client.
- Orca's server keeps the `SSH_AUTH_SOCK` of the connection that started it;
  after a reconnect that socket is gone. Processes Orca starts, also without
  bash, take the environment of a login shell, so `/etc/profile.d` reaches
  them.
- Orca imports `Host` blocks, not `Match` blocks.
- A changed server identity (a new home) blocks the target with "Orca server
  version is incompatible" (internal reason `server-replaced`); `orca
  environment forget` and a reconnect repair it.
- Orca's server names its state after `/etc/machine-id`
  (`~/.orca-remote/hosts/<key>/`, `~/.orca-<key>`): a home that sees a
  machine id other than the one in `~/.orca-remote/orcad-machine.json` counts
  as shared by several machines, and each id gets its own server with its
  own E2EE key. The Ubuntu image's `/etc/machine-id` changed with every
  build (a package writes it), so a rebuilt sandbox image gave a new server
  in the same home, and the desktop refused it with
  `orcad_identity_mismatch` ("Remote Orca runtime returned an unexpected
  E2EE handshake frame"), although the host key had not changed. The
  entrypoint therefore keeps the machine id on the `hostkeys` volume.
- After a restart of the sandbox (a rebuild, a host reboot), Orca never
  started its server again: the desktop showed "Orca couldn't confirm that
  its server on <box> is answering" and retried for hours, and orcad's log
  stayed silent. The old orcad's files stayed in the home volume
  (`~/.orca/orcad.lock`, `~/.orca/orca-runtime.json`, `.orcad-readiness`
  and `.orcad-pid*` in `~/.orca-remote/orcad-<version>/`). Orca's launch
  guard sees the new boot ID, but breaks a lock only on a filesystem in its
  list of local ones (ext4, btrfs, tmpfs, overlay, ...), as another machine
  might share the home. In the sandbox every volume is `9p` (gVisor's
  gofer), so every launch ended in `ORCAD_LAUNCH_BLOCKED`. Deleting the
  files let the next connect start orcad. Seen twice with Orca 1.4.313
  (orcad 0.1.0+585f4d07383d, runsc release-20261207.4); the guard read
  from the launch script, not run under crun. Reported as
  stablyai/orca#73771; related: #32177 (the same lock on a host without a
  machine ID, fixed in orcad) and #71608 (the guard's fix, WSL only). → The
  entrypoint deletes these files at every start
  (`platform/base/common/sshd/orca-stale-lock`); a new container runs no
  orcad, and only its sandbox mounts the home.
- Orca creates worktrees under `workspaceDir` (default `~/orca/workspaces`),
  not next to the main repository.
- Orca runs no tmux: its server (orcad) owns the terminals, and agents in
  them keep running when the desktop app disconnects or closes. It starts
  orcad with `nohup` (`src/main/managed-server/install/orcad-remote-launch.ts`);
  in the sandbox orcad runs with parent PID 1. Tested with Orca 1.4.311 and
  a box (runsc release-20261207.4), a terminal counting once a second,
  driven through Orca's CLI (`orca-ide terminal create/read`): after
  killing Orca's `ssh` to the box, Orca connected again within 5 s; with
  the jump host stopped for 90 s, at once after it came back. Both times
  the same terminal went on, with no gap in the count. During the 90 s
  `orca-ide host list` still showed the box as `connected`. Each connect
  left one `ssh -W` (the ProxyJump part) running under `systemd --user`
  with an open session on the jump host; who starts it is not clear yet.
  Not tested: quitting the desktop app itself. tmux inside Orca's terminal
  has open issues in Orca (flicker with Claude Code, #18607; scrolling,
  #22365; agents in tmux not detected, #7797), and Orca's login-shell
  probe leaves tmux servers behind when a shell rc file starts tmux
  (#40489). So tmux is for plain `ssh` and VS Code Remote-SSH, not for
  Orca's terminals.

## A box as Quadlet units

Can a box run as Quadlet units (systemd, `~/.config/containers/systemd/`)
instead of two Compose projects? Tested with `experiments/quadlet.sh`
(Podman 6.2.1): an internal network, a Postgres sidecar with a healthcheck
and `Notify=healthy`, and the sandbox from `agent-containers-base`.

- **Runtime per container:** `GlobalArgs=--runtime=<path>/runsc-rootless`
  runs the sandbox under gVisor. Quadlet calls plain `podman run`, which honours
  `--runtime`; only the Compose API ignores it. No private Podman service.
- **Order:** with `After=` on the sidecar and `Notify=healthy` there, the sandbox
  started 70–560 ms after the sidecar became healthy.
- **keep-id** (`UserNS=keep-id`, `User=0`), the internal network, the
  shared network with `NetworkAlias=` and the SSH login through the jump
  host work as with Compose.
- **Autostart:** with `[Install] WantedBy=default.target` the generator puts
  the unit into `default.target`; systemd starts it at login, without
  `podman-restart.service`.
- **Isolation:** a unit that fails to start (missing image) leaves the other
  units running; each unit is its own service.
- **Coupling:** with `Requires=` on the sidecar, restarting the sidecar
  restarts the sandbox too. With `Wants=` (plus `After=`) the sandbox keeps running and
  the start order still holds.
- → agent-containers runs every box and the jump host as Quadlet units,
  with `Wants=` from the sandbox to its sidecars.
- **Init container** (tested with `experiments/quadlet.sh`): a `.container`
  unit with `[Service] Type=oneshot`, the sandbox's image, gVisor (`--runtime`),
  `UserNS=keep-id:uid=1000,gid=1000` with `User=1000` and the home volume.
  With `Wants=` and `After=` on it, the sandbox started about 130 ms after it
  finished; what it wrote into the home belonged to uid 1000 and the sandbox saw
  it. Without `RemainAfterExit` the oneshot goes inactive when done, so it
  runs again at every start of the sandbox. When it failed (exit 1), the sandbox started
  anyway.

## Secrets through an egress proxy

Can git, `gh` and an MCP server in the sandbox reach GitHub without a key
or token there? Tested on one box with KeePassXC as the Secret Service and
`ForwardAgent no` for the box: a Caddy sidecar (crun) on the box's
`services` network and its `egress` network (its way out). First with
plain HTTP (`insteadOf` to `http://egress-proxy:8080/github/…`), then
with TLS under GitHub's own names.

- **Git over plain HTTP:** fetch, push and deleting a branch work through
  the proxy. Without a forwarded agent `ssh git@github.com` is refused;
  other repositories and `api.github.com` got `403` from the proxy.
- **Auth header:** GitHub took the token for git only as `Basic` with the
  user `x-access-token`; `Bearer` got `401`. Caddy cannot encode base64, so
  the sidecar's entrypoint builds the value from the secret.
- **gh over plain HTTP:** with the remote rewritten to the proxy, `gh`
  found no GitHub host ("none of the git remotes … point to a known GitHub
  host"), and it talks to its hosts only over HTTPS.
- **TLS under GitHub's names:** network aliases on the sidecar's
  `services` attachment (`Network=…:alias=github.com,alias=api.github.com,
  …`) make the names resolve to the proxy in the sandbox. `NetworkAlias=`
  replaced those per-network aliases and must go. aardvark-dns answers the
  aliases on every network, so the proxy resolved them to itself, too: it
  looks the real addresses up from public resolvers (`dynamic a`). Caddy
  signs the names with its `internal` issuer from a CA made with
  `openssl` with name constraints (`github.com`, `api.githubcopilot.com`);
  the image trusts it (`update-ca-certificates`, `NODE_EXTRA_CA_CERTS` in
  `/etc/environment`, which reaches SSH sessions through `pam_env`).
- **What works then:** git fetch and push (`insteadOf` from the SSH URL to
  `https://github.com/`), public clones and release downloads without the
  token, `gh api`, `gh repo view` and `gh pr list` with `GH_TOKEN` set to a
  placeholder the proxy replaces, a private repository outside the token
  gives `404`, and Claude Code connects to GitHub's hosted MCP server
  (`https://api.githubcopilot.com/mcp/`) without a header (46 tools).
- **CA file mode:** Claude Code warned "Ignoring extra certs … Permission
  denied" for a certificate with mode 600; → `box up` gives it mode 644.
- **As part of the platform** (`egress.toml`, see
  `platform/sidecars/egress-proxy/`): the same results with nothing added
  to the box's Dockerfile or gitconfig. The sandbox mounts the CA's
  certificate and a file of variables; its entrypoint (root, at every
  start of a new container) runs `update-ca-certificates` and appends the
  variables to `/etc/environment`. `insteadOf` comes as `GIT_CONFIG_COUNT`,
  `GIT_CONFIG_KEY_0`, `GIT_CONFIG_VALUE_0`, which pam_env passes as written.
- **Git only** (`api = false`): fetch and push work; `gh` gets `401`, the
  MCP server does not connect, and a header the sandbox sends itself is
  removed. Public API requests still pass, under GitHub's limit for
  anonymous requests, 60 an hour per address, which the box shares with the
  host: a GraphQL request then got `403` "API rate limit exceeded".
- **Driver path:** a Podman secret with the shell driver keeps the driver's
  path and needs it to be deleted: after moving the driver, `podman secret
  rm` failed until a link put it back at the old path. → `box up` installs
  the driver to `~/.local/share/agent-containers/`, outside the repository.
- **GitLab** (gitlab.com, a project access token; GitLab's documentation
  now names project and group access tokens on gitlab.com for Premium and
  Ultimate only, and a free account could not create one in December
  2026): the same pattern under one name, `gitlab.com`, for git, the
  API (`/api/v4/`, `/api/graphql`) and `glab`. Git takes the token only as
  Basic auth, with any user name (`oauth2`), not as Bearer; the API takes
  Bearer. Clone with the SSH URL, push and deleting a branch work; `glab api
  user` answers as the token's bot user; a header `PRIVATE-TOKEN` the sandbox
  sends is removed. GitLab's MCP server (`/api/v4/mcp`) answers through the
  proxy with `403` "MCP server not enabled for any of your groups": it needs
  turning on per group.
- **IPv6:** gitlab.com resolves to IPv4 and IPv6 addresses, github.com to
  IPv4 only. The box's networks have no IPv6, so about every other
  connection to GitLab failed (`502`, "network is unreachable"; for git
  "expected flush after ref listing"). → the proxy resolves IPv4 only
  (`versions ipv4`).
- **One token, every way** (a box with `api = true` and a fine-grained
  token for one private repository A; B private and outside the token;
  curl and gh 2.46 in the sandbox): REST (`/repos/…`) and GraphQL
  (`repository(…)`) read A and answer B with `404` and `NOT_FOUND`; REST
  writes on A (a label: `201`, deleted: `204`), on B `404`; `gh repo view`
  and `gh label create` on A work, on B "Could not resolve to a
  Repository"; `gh issue list` on A fails with "Resource not accessible by
  personal access token": the token lacked Issues. The token's
  permissions are the limit on every way; a proxy rule per path cannot
  hold for GraphQL and MCP, which name no repository in the path. → one
  token per host and box; a repository's own key only for SSH
  (`deploy_key`).
- **GitHub's MCP server picks its tools by path and header,** and the
  proxy passes both (`tools/list`): `/mcp/` 47 tools (19 that write),
  `/mcp/readonly` or `X-MCP-Readonly: true` 28 (0), `/mcp/x/all` or
  `X-MCP-Toolsets: all` 156 (80), `/mcp/x/all/readonly` 89 (0); another
  path gets the proxy's `403`. `label_write` creates a label on A and
  fails on B ("Failed to find repository"). A read-only tool set is no
  limit: REST wrote with the same token.
- **Release assets:** `uploads.github.com` is an alias of the proxy, with
  the API's token: `gh release create`, `upload`, `download` and `delete`
  work on A (certificate from the proxy's CA). Before it was one, the
  request reached GitHub with the sandbox's placeholder instead of the
  token.
- **A token from a file, replaced while the proxy runs**
  (`experiments/token-file-reload.sh`, Caddy v2.11.9): `request_header
  Authorization "{file./run/tokens/x}"` reads the file at each request
  and drops a trailing newline. A file replaced by rename reaches the
  next request on the same client connection; against `api.github.com`
  a wrong token gave `401`, the right one `200` on the same connection,
  without a restart or reload. Replaced by rename 4000 times during 6000
  requests: none torn; overwritten in place: 10 % torn or empty. A
  missing or empty file sends an empty header (Caddy logs the path, not
  the content). About 5,500 requests/s from a file against 6,600 from
  the environment. No token value in Caddy's log.
  In the box's proxy: the files in `/run/egress-tokens/` (mode 600, the
  tmpfs 700), no `TOKEN_<n>` in Caddy's environment; a wrong
  `bearer-0`, put in by rename, failed `gh api` at once while git went
  on, and the right one, put back, worked again, without a restart.
- **A token through Caddy's admin API** (`experiments/token-admin-reload.sh`,
  Caddy v2.11.9): a `PATCH` of the header's value on the admin socket
  takes 1.4 ms, and the next request carries it; against
  `api.github.com` a wrong token gave `401`, the right one `200`. Every
  change reloads the server: it closes kept client connections, and
  requests that arrive at that moment fail. During 200 changes 20 ms
  apart: none with a wrong value, but 22 of 6,500 requests on new
  connections failed (`RemoteDisconnected`) and 1 of 16,100 with curl
  (`000`). A 50 MiB download running through a change finished intact.
  `GET /config` returns the token; by default Caddy writes the changed
  configuration, the token with it, to `/config/caddy/autosave.json` in
  the container; `"persist": false` keeps it off the disk.
- **Hosts outside the proxy:** `codeload.github.com` answers with
  GitHub's own certificate. A private file over
  `raw.githubusercontent.com` gets `404`; the same file over the API's
  contents endpoint `200`.
- **No token in the sandbox:** not in `env`, `/proc/*/environ`, the home
  volume or the workspace (searched from the host for the token and its
  base64 form); not in the proxy's log or `podman inspect`.
- **Podman secret:** the default `file` driver stores the value in plain
  text under `~/.local/share/containers/storage/secrets/`. A `shell` driver
  (`platform/host/secret-service-driver.sh`) keeps only the attributes of the
  Secret Service item and runs `secret-tool lookup` at each start.
- **Locked Secret Service:** the lookup opens KeePassXC's unlock dialog and
  waits; the sidecar stays `activating` and starts after the unlock. The
  default start timeout (45 s) would fail it and ask again; →
  `TimeoutStartSec=infinity`.
- **Secret Service not running:** `secret-tool` fails at once ("The name is
  not activatable"); after five quick restarts systemd gave up
  (`start-limit-hit`) and the proxy did not return when KeePassXC started.
  → `StartLimitIntervalSec=0` and `RestartSec=30`: it came back on its own
  about 20 s after KeePassXC was started and unlocked.
- **At login** (after a reboot): the box's units start before KeePassXC.
  The proxy failed three times as above and started at the fourth try,
  about 90 s after the rest of the box; git, `gh` and `glab` in the box
  worked without a manual step.
- **The sandbox** kept running in every case (`Wants=` on the sidecar).
  Without KeePassXC it was not reachable anyway: the ssh-agent's keys come
  from KeePassXC too.
- **Orca** reconnected on its own after the restart, without a forwarded
  agent; git in its terminal works through the proxy.
- **Another Secret Service:** a D-Bus activation file of KDE's `ksecretd`
  (`org.kde.secretservicecompat`) is installed; it does not claim
  `org.freedesktop.secrets`, so nothing else answered while KeePassXC was
  not running.

### Cloning like the init container

Can a container like the init container (the sandbox image, gVisor,
keep-id, uid 1000) clone a box's repository through the egress proxy,
instead of `box up` on the host? Tested with `experiments/init-clone.sh`
on running boxes, with a public and with a private GitHub repository in
`repos` (a fine-grained token with Contents and Metadata read; Podman
6.2.1).

| Case | Result |
|---|---|
| `outbound` network only, as the init container today | public: clones directly from GitHub, the proxy sees nothing; private: "could not read Username" (no token) |
| `outbound` + `services`, without the proxy's CA | refused: "certificate signer not trusted" (the hoster's name resolves to the proxy) |
| `outbound` + `services`, CA by `GIT_SSL_CAINFO`, https URL | public and private: clone through the proxy (its log: `info/refs`, `git-upload-pack`, 200) |
| the same with the `git@` URL and the proxy's `GIT_CONFIG_*` variables (`--env-file run/egress-proxy/environment`) | public and private: clone through the proxy; `.git/config` keeps `git@github.com:…` |
| as before, into a home volume instead of a bind mount | public and private: clone through the proxy |

- The clone belongs to uid 1000 inside, and on the host to the host user
  in a bind mount (keep-id), as files the sandbox writes.
- `update-ca-certificates` needs root; the init container runs as uid
  1000, so the CA goes in by `GIT_SSL_CAINFO`, not into the system store.
- The proxy's rule holds for a clone: a private repository not in
  `repos` got `401` from GitHub through the proxy, the same one in
  `repos` cloned (200).
- Not tested: a clone while the proxy waits for the Secret Service.

## LLM credentials through an egress proxy

What does Claude Code send, and where, with a credential the proxy
replaces? `experiments/claude-code-auth.sh` (Claude Code 2.1.353): an
internal network, a DNS server that points every name at a recorder
(Caddy with a CA of its own, in the client's system store), placeholders
for every credential.

| Credential | Header | Hosts that got it |
|---|---|---|
| `ANTHROPIC_API_KEY` | `X-Api-Key` | `api.anthropic.com` only |
| `ANTHROPIC_AUTH_TOKEN` | `Authorization: Bearer` | `api.anthropic.com` only |
| `CLAUDE_CODE_OAUTH_TOKEN` | `Authorization: Bearer`, `anthropic-beta: oauth-…` | `api.anthropic.com` only |
| `.credentials.json` (a `/login`) | the same | `api.anthropic.com`; the refresh token to `platform.claude.com/v1/oauth/token`, in the JSON body (`grant_type=refresh_token`, `client_id`, `scope`) |

- **No check of the format:** placeholders such as `placeholder-api-key`
  went out as they were.
- **The system store is enough:** Claude Code trusted the recorder's CA
  from `/usr/local/share/ca-certificates/` without `NODE_EXTRA_CA_CERTS`.
- **A login's scopes:** `user:profile user:inference
  user:sessions:claude_code user:mcp_servers user:file_upload
  user:plugins`. After a `401` Claude Code tried to refresh, and kept
  `.credentials.json` as it was when that failed.
- **Remote Control** stopped at the profile (`/api/oauth/profile`) with
  a placeholder; with a real login see below.

An API key in the box's proxy (`box.toml` `api_keys`), one box:

- **Requesty** (`router.eu.requesty.ai`, `Authorization: Bearer`): `curl`
  with the placeholder got a model's answer; Claude Code with
  `ANTHROPIC_BASE_URL=https://router.eu.requesty.ai` and
  `ANTHROPIC_AUTH_TOKEN` set to the placeholder answered through it.
  Requesty refuses `x-api-key` (`401`).
- **Its own header:** a key with `header = "x-api-key"` replaced the
  sandbox's own `x-api-key` (checked at httpbin.org, which shows the
  headers it got); the sandbox's `Authorization` passed as it was.
- **Caddy's log** shows the request as the sandbox sent it: its own
  `x-api-key`, never the key; `Authorization` is redacted.

A real `/login` (a Claude subscription) through a proxy that keeps the
tokens, first in a harness of the same kind as `claude-code-auth.sh`, then
in a box (`box.toml` `logins = ["claude"]`):

- **The token endpoint** (`platform.claude.com/v1/oauth/token`) answers
  the login (`authorization_code`) and each refresh with `access_token`
  (`expires_in` 28800: 8 hours), `refresh_token`
  (`refresh_token_expires_in` about 28 days), `scope`, `token_type`,
  `account`, `organization`, `token_uuid`. Claude Code took placeholders
  for both tokens and refreshed with the refresh placeholder; the proxy
  put the kept one in.
- **Hosts with the access token:** `api.anthropic.com`, and
  `mcp-proxy.anthropic.com` for claude.ai's connectors, which worked with
  the token the proxy set. The other hosts it reached
  (`downloads.claude.ai`, `github.com`, telemetry) got no token.
- **Remote Control** worked: `/v1/code/sessions` and `/bridge` on
  `api.anthropic.com` with the access token; the bridge answers with a
  session token of its own (`sk-ant-si-…`), which the session's other
  requests carry and Claude Code holds in memory only. The proxy passes
  it as it is.
- **In the box:** after the login `.credentials.json` held only the
  placeholders and no other file of the home a token. A restart of the
  proxy, then `box down` and `box up`, needed no new `/login`: the first
  request got a `401`, Claude Code refreshed with the placeholder, the
  proxy used the refresh token the host had given back from the Secret
  Service, and the host kept the new one within the minute.

A remote MCP server with a login of its own (Miro's,
`https://mcp.miro.com/`, Claude Code 2.1.353, `box.toml`
`logins = ["miro"]`):

- **One host for everything:** the server answers `401` with
  `resource_metadata`; its metadata names itself as the authorization
  server, with `/authorize`, `/token` and `/register` (dynamic client
  registration) on `mcp.miro.com`.
- **The login:** `claude mcp add --callback-port 33418`, `/mcp`,
  "Authenticate"; the browser came back over a forwarded port
  (`ssh -L`). With a team's account it worked; with a personal one Miro
  refused (why is untested). `.credentials.json` holds the placeholders
  under `mcpOAuth` and no client secret.
- **Refresh:** with the access token made to look expired, Claude Code
  refreshed with the placeholder; Miro answered `200` to the kept refresh
  token. The access token lasts about an hour.
- **A restart of the proxy** needed no new login: the host gave the
  refresh token back, as for Claude.
- **By its URL** (`custom_logins` with `url`, the placeholders of the
  login before): `box up` found `mcp.miro.com/token`; Claude Code went on
  without a new login. With a wrong `token_endpoint` the proxy blocked
  Miro's metadata (`502`, the reason in its log); a server that never
  answered got `503` from the proxy, and `box up` a warning.
- **The proxy logs in** (`logins = ["miro"]`, `box login miro`): the
  keeper registered a client (Miro took `token_endpoint_auth_method
  none`), the browser came back to `127.0.0.1:<port>`, and Miro took the
  code with PKCE. Claude Code with the server added without a login
  showed it connected; in the box no file named Miro or held a token.
  From the sandbox the metadata and `/register` got `403`, and Miro's
  `401` came without `WWW-Authenticate`.
- **A refresh right before a restart:** Miro replaces the refresh token
  at each refresh, and so does Claude. A `box up` 23 seconds after a
  refresh of Claude's, before the timer's minute, started the proxy with
  the old refresh token from the Secret Service; Claude refused it
  (`400`) and wanted a new `/login`. With the proxy's `ExecStop=` copying
  the refresh token out first, a forced refresh of Miro's followed at
  once by a restart kept the login: the Secret Service held the new
  token, and the keeper refreshed with it.
- **GitLab's MCP server on gitlab.com** (`url = "https://gitlab.com/api/v4/mcp"`,
  a group on the Free tier with "MCP client access" on): `box up` found
  `gitlab.com/oauth/token` and `/oauth/register`, scope `mcp`; `box login`
  worked; Claude Code listed the group's projects through it, with no
  GitLab token in the box. The token goes only to `/api/v4/mcp` (the
  resource of the metadata): `/api/v4/user` got `401`, `/explore` `200`;
  git over SSH to gitlab.com still worked (the SSH proxy, not the name).
  With https repositories on gitlab.com the proxy renders one site:
  `caddy adapt` keeps the login's rules before the repositories' and the
  API's.
- **GitLab's MCP server on the test GitLab** (self-managed, `config.toml`
  with port 8443 and its own CA; `url =
  "https://gitlab.169-254-1-2.sslip.io:8443/api/v4/mcp"`, next to https and
  SSH repositories there with `api = true`): the metadata names every
  endpoint with the port. `box login` registered a client and logged in
  through the keeper's listener (`upstream_host`, port 8443, the CA); from
  the sandbox the MCP server answered on 8443 and 443 (`tools/list`),
  `/api/v4/user` got the group token (`api`), the metadata, `/oauth/authorize`
  and `/oauth/register` got `403`; after a restart of the proxy `503`
  for a second, then `200`. A first version compared the endpoints' host
  with its port to the site's name and so let `/oauth/authorize` and
  `/oauth/register` pass: the endpoints are matched by name now. The host
  cannot reach the test GitLab under its name (`169.254.1.2` exists only in
  the containers), so `box up` cannot read its metadata; the test put what
  `discover()` read through the host's address into
  `run/egress-proxy/logins/<name>.json`. A GitLab in the LAN has no such
  gap.
- **A server's step-up in Caddy** (v2.11.9, in the proxy image, against a
  made-up server answering `403` with `insufficient_scope` and the real
  keeper): `handle_response` with a matcher on `status 403` and the
  header, then `forward_auth` to the keeper, passed the challenge and
  gave the agent the keeper's `403`; other answers passed unchanged. The
  placeholder needs Go's spelling, `{rp.header.Www-Authenticate}`
  (`WWW-Authenticate` stays empty). A `reverse_proxy` to the keeper in
  `handle_response` failed with `502` ("ContentLength=7 with Body length
  0": the request's body was read already), also with `request_body`
  `set ""`, `request_header -Content-Length` or `request_buffers`;
  `forward_auth` sends none. Neither Miro nor GitLab asked for a step-up.
- **Just after a restart of the proxy** the access token is missing until
  the keeper refreshes. A request then went out without one, got `401`,
  and Claude Code tried its own login (metadata `403`, `/register` `404`),
  marked the server as needing a login (`~/.claude/mcp-needs-auth-cache.json`)
  and gave it up for that session. With `503` in that window and the
  keeper checking every 2 seconds, requests right after a restart got
  `503` for about 2 seconds, then `200`, and Claude Code used the server.
- **The Claude hosts** (`platform.claude.com`, `api.anthropic.com`,
  `mcp-proxy.anthropic.com`, `claude.ai`) publish no OAuth metadata
  (`404`), so the check passes them as they are.

## Git over SSH through an agent in a sidecar

For hosters that take git only over SSH, and for deploy keys: can the
sandbox use a key without holding it? Tested with
`experiments/ssh-agent-sidecar.sh`: a sidecar (crun) holds a deploy key in
its `ssh-agent` and offers the agent on a TCP port (`socat`); the sandbox
(gVisor) turns that into a local `SSH_AUTH_SOCK` with `socat`, so no host
socket goes into gVisor. Two SSH git servers trust the same key.

- **Plain key:** the sandbox pushes to the one server, logs in to the
  other, and signs arbitrary data (`ssh-keygen -Y sign`). No key file in
  the sandbox, but the agent signs anything for it.
- **Bound key** (`ssh-add -h <host>`, OpenSSH 8.9+): pushing to that host
  works; the agent refuses the login to the other server and the signing
  of arbitrary data ("agent refused operation").
- **Binding goes by host key:** with both servers built from one image
  (host keys made at build time, so the same) the bound key still logged
  in to the other server. ssh-add takes the host key from `known_hosts`
  when the key is added.
- **Key from the Secret Service:** KeePassXC returns a private key stored
  with `secret-tool store … < key` byte for byte, newlines included. As a
  Podman secret through `platform/host/secret-service-driver.sh` it reaches
  the sidecar as a variable; the entrypoint moves it into a shell variable,
  unsets it, and pipes it into `ssh-add -`. Then it is in no file and not
  in the environment of `socat` (pid 1); `ssh-agent` starts after the
  unset. `podman exec` hands the secret's variable to every process it
  starts.
- **Deleting:** `secret-tool clear` moved the KeePassXC entry into the
  database's recycle bin without asking; reads did not ask either. Any
  process of the host user can read and delete entries this way; the
  sandbox has no access to the host's D-Bus.


### SSH to a name the egress proxy holds

In a box, `github.com` is an alias of the egress proxy on the services
network, so an SSH remote to it lands at the proxy, which does not listen on
port 22. Can SSH and HTTPS to the same host work side by side? Tested with
`experiments/ssh-proxycommand.sh`: a stand-in for the proxy holds the
names; the sidecar runs tinyproxy as a CONNECT proxy (port 22 only, to named
hosts) next to the ssh-agent with a key bound to those hosts; the sandbox
(gVisor) sends every SSH connection through it with `ProxyCommand socat -
PROXY:<sidecar>:%h:%p,proxyport=8888`, GitHub's host keys from its API and
`StrictHostKeyChecking yes`.

| Sidecar on | github.com for the sidecar | ssh github.com | push to a local server whose name is also an alias | host not allowed |
|---|---|---|---|---|
| the network with the aliases | the proxy | fails | fails | fails |
| a network of its own with the sandbox | GitHub | `Permission denied (publickey)` | works | `CONNECT git-other:22: Filtered` |

- **Its own network:** the sandbox on the aliases' network and the
  sidecar's; the sidecar on that one and on a network with DNS to the
  internet. "Permission denied (publickey)" with a throwaway key means the
  real GitHub answered and its host key checked out.
- **On the aliases' network** the sidecar resolves the names to the proxy as
  well: `ssh-keyscan` found no host key and the sidecar stopped.
- **DNS:** on Podman's default network alone the sidecar resolved no
  internet names (it has no DNS); it needs a network with DNS, like the
  proxy's egress network.
- **Without `ProxyCommand`:** "connect to host github.com port 22:
  Connection refused" (the proxy).
- Not tested: the sidecar as a unit, the init container through it. A
  login with real deploy keys: next section.

### Several keys for one host

ssh offers the agent's keys for a host in turn, and GitHub takes the first
one it knows, whatever repository it belongs to. Can a repository pick its
key without changing its URL? Tested with `experiments/ssh-deploy-keys.sh`
against a test repository on GitHub, in the setup above (own network):
the sidecar's agent holds two deploy keys of that repository, both bound to
github.com, B read-only and first in the agent, A with write access.
`core.sshCommand = ssh -o IdentitiesOnly=yes -i <public key>` comes into the
clone's `.git/config` by `git clone -c`; the sandbox's ssh settings are in
`/etc/ssh/` (ssh reads `~/.ssh` from the home in passwd, not from `$HOME`).

| `core.sshCommand` | keys offered | key GitHub took | clone | push |
|---|---|---|---|---|
| none | B | B | works | "The key you are authenticating with has been marked as read only" |
| `-i` A's public key | A | A | works | works |
| `-i` B's public key | B | B | works | read only, as above |
| `-i` a key the agent does not hold | – | – | Permission denied (publickey) | – |

- **The problem is real:** without a choice, the first key GitHub knows
  wins; with B unregistered, GitHub refused it and ssh went on to A.
- **`IdentitiesOnly` with a public key file works through the forwarded
  agent:** ssh offers only that key, and the agent in the sidecar signs with
  it. The private key never reaches the sandbox.
- **The agent can change the line**, but only to a key the sidecar already
  offers; a key the agent does not hold gets nowhere.
- Not tested: GitLab.

### A host alias per key, with the real URL

The same choice without a setting in the clone: tested with
`experiments/ssh-host-alias.sh` against two test repositories on GitHub. The
sidecar's agent holds a deploy key of repository 2 first, then the default
key (a deploy key of repository 1 with write access), both bound to
github.com. The sandbox ships, in `/etc`:

- `ssh_config.d/`: `Host github.com-repo2` (`HostName github.com`,
  `IdentityFile` with repository 2's public key, `IdentitiesOnly yes`) and
  `Host github.com` (the default key's public key, `IdentitiesOnly yes`),
  before the `ProxyCommand` of the sidecar;
- `gitconfig`: `url."git@github.com-repo2:<repo 2>".insteadOf` for
  `git@github.com:<repo 2>` and `ssh://git@github.com/<repo 2>`.

Which URLs the rewrite reaches (`git ls-remote --get-url`):

| URL | rewritten to the alias |
|---|---|
| `git@github.com:<repo 2>.git`, without `.git`, `ssh://git@github.com/<repo 2>.git` | yes |
| `git@github.com:<repo 2>-other.git` | **yes**: `insteadOf` matches a prefix, not a name |
| `git@github.com:<repo 1>.git`, `https://github.com/<repo 2>.git` | no |

| case | key GitHub took | GitHub greets it as | clone |
|---|---|---|---|
| no settings, repository 1 | repository 2's | repository 2 | "ERROR: Repository not found." |
| no settings, repository 2 | repository 2's | repository 2 | works |
| settings, repository 1 | the default | repository 1 | works, push works |
| settings, repository 2 (`.git`, without, `ssh://`) | repository 2's | repository 2 | works |

- **A deploy key of another repository first in the agent** breaks every
  repository it does not belong to, with "Repository not found".
- **The alias passes the sidecar:** `%h` in the `ProxyCommand` is the
  `HostName`, so the CONNECT filter for github.com lets it through; the
  known_hosts check and the agent's binding (`ssh-add -h github.com`) work
  with the alias.
- **`Host github.com` with `IdentitiesOnly` gives every other repository the
  default key**, whatever order the agent holds its keys in.
- **The rewrite reaches a clone that exists:** `.git/config` keeps the real
  URL (`git remote get-url` shows it rewritten); a fetch without
  `/etc/gitconfig` (`GIT_CONFIG_NOSYSTEM=1`) gets the default key and
  "Repository not found", with it the fetch works.
- **The prefix is a pitfall:** an entry for `<repo>` also catches
  `<repo>-other`, which then gets the wrong key and "Repository not found".
  Bounded entries (`<repo>.git` only) would miss the URL without `.git`.
- Not tested: GitLab; a key bound with `ssh-add -h` to the alias name.

### The sidecar ends SSH and picks the key by path

A tunnel or jump host sees only the host: git names the repository in the
command it sends after the login, inside the encrypted session. Tested with
`experiments/ssh-sidecar-forcecommand.sh` against the same two repositories:
the sidecar runs sshd (Alpine) for user `git` with `ForceCommand`; the
sandbox's ssh_config sends `github.com` there (`HostName` the sidecar,
`HostKeyAlias github.com`), and its known_hosts holds the sidecar's host key
under github.com's name; both files are read-only mounts into the stock base
image. The sandbox logs in either with a key of its own or without one (see
below). The sidecar makes its host key once on a volume. The ForceCommand
reads `SSH_ORIGINAL_COMMAND`, allows `git-upload-pack`, `git-receive-pack`,
`git-upload-archive`, `git-lfs-authenticate` and `git-lfs-transfer` only
(the last two with `download` or `upload`), strips quotes, a leading `/` and
`.git`, refuses a
path that is not `owner/repo` or deeper (no `..`, no other characters),
looks it up in a map (path, key, `rw`/`ro`, default key for the rest) and
runs `ssh -i <key> git@<host> '<command>'` itself (`git-lfs-*` with the
path unquoted: GitHub keeps quotes as part of it, "invalid repository").
The keys are files in the sidecar; the sandbox has no agent.

| case | sidecar chose | result |
|---|---|---|
| repository 1, clone and push | default key, rw | works |
| repository 2, clone | its key, ro | works |
| repository 2, push | – | refused by the sidecar: "read-only" |
| repository 2 without `.git`, `ssh://` form | its key | works |
| `<repo 2>-other` | default key | "Repository not found" (the default key's answer, no prefix match) |
| `-c protocol.version=0` | default key | works |
| `git-lfs-authenticate <repo 1>.git download` | default key | JSON with `href` and an `Authorization` header |
| `git-lfs-authenticate <repo 2>.git upload` | – | refused by the sidecar: "read-only" |
| `git-lfs-transfer` | default key | GitHub: "Invalid command"; GitLab: "Unknown command" |
| `ssh git@github.com id`, `ssh -T git@github.com` | – | refused: "only git commands" |
| `ssh -W api.github.com:443 git@github.com` | – | "administratively prohibited" (`DisableForwarding`) |

- **The choice is by the exact path**, with the real URL and no setting in
  the sandbox but the host and its key; nothing the agent changes in git or
  ssh reaches another key.
- **Read-only is enforced in the sidecar**, before GitHub sees the push.
- **The sandbox can use the keys for git only**: no shell, no forwarding,
  no agent to sign with.
- **`GIT_PROTOCOL` passes** (`AcceptEnv`, then `SetEnv`): fetches arrive
  with `version=2`, and the server answers `version 2`
  (`GIT_TRACE_PACKET`); pushes send none (git uses v0 for `receive-pack`).
- Works with the sandbox under gVisor and the sidecar on an internal network
  plus one with internet.
- **The sandbox needs no key of its own:** with user `git` given an empty
  password and `PasswordAuthentication yes` plus `PermitEmptyPasswords yes`,
  ssh's `none` method logs in (`IdentityFile none` in the sandbox), with the
  same results as with a login key. Only the sandbox and the init container
  reach the sidecar's network either way.
- **ssh_config and known_hosts as read-only file mounts** into the stock
  base image work under gVisor; the box's files need nothing in the image.
- **The host key stays across a restart** of the sidecar when it lives on a
  volume (same fingerprint, the sandbox's known_hosts still holds); read
  once after the first start (`podman exec … cat`), as a CLI would.
- **LFS over SSH stops at authentication:** `git-lfs-authenticate` passes
  and returns a short-lived token for the LFS API over HTTPS (`href` on the
  host, GitLab: `gitlab.com`); `git-lfs-transfer` (LFS entirely over SSH)
  neither GitHub nor GitLab.com offers. The LFS objects themselves would
  then go over HTTPS, with that token in the sandbox.
- **GitLab (gitlab.com) gives the same results**, with two projects and a
  deploy key each (one with write access, one without; host keys by
  `ssh-keyscan`, fingerprints as GitLab publishes them). A project the key
  cannot see answers "The project you were looking for could not be found
  or you don't have permission to view it." A nested project
  (`group/sub/project`) passes the sidecar with its full path: clone and
  push work (with a read-only deploy key GitLab answers "This deploy key
  does not have write access to this project").
- Not tested: an LFS transfer through the egress proxy (with the token
  from `git-lfs-authenticate`, or the proxy's own); `git-lfs-transfer`
  against a server that offers it (the sidecar passes it through);
  KeePassXC locked when it starts. The sidecar as a unit: next section.

### The SSH proxy as a box's sidecar

The design above as the platform's SSH proxy (`platform/sidecars/ssh-proxy/`),
tested with a box on GitHub: two SSH repositories, the first with the
host's key, the second with its own (then `secret`, now `deploy_key`), each a deploy key
with write access stored in KeePassXC; an https repository on another
host next to them; later two gitlab.com projects as a second git host.

| case | result |
|---|---|
| `box up` | GitHub's host keys from its API into `ssh_known_hosts`; one Podman secret per key; the proxy healthy |
| init-workspace, the second repository missing | cloned over SSH with its own key |
| clone and push of both repositories in the sandbox | work, each with its key (pushes to a throwaway branch, deleted again) |
| a repository of the account that is not in `repos.toml` | refused by the proxy, "is not in the box's repos.toml" |
| `ssh git@github.com id`, `ssh -T git@github.com` | refused: "only git commands" |
| `ssh -W github.com:443 git@github.com` | "administratively prohibited" |
| `ls-remote` with `GIT_TRACE_PACKET` | the server answers `version 2` |
| the proxy restarted | same host key (volume); the sandbox's known_hosts still holds |
| `box up` again, without a terminal | nothing asked: the host keys come from `ssh_known_hosts` |
| a new host (gitlab.com) without a terminal | `box up` stops before anything runs: "not confirmed yet" |
| a second host: two gitlab.com projects next to the GitHub ones, one in a subgroup with its own key | `box up` in a terminal showed gitlab.com's three fingerprints from `ssh-keyscan` (the ones GitLab publishes), kept them after the confirmation, created both Podman secrets; init-workspace cloned both; gitlab.com got port 2201, github.com kept 2200 |
| push to both gitlab.com projects | works, each with its key (throwaway branch, deleted again); GitHub still works |
| a gitlab.com project not in `repos.toml`, `ssh -T git@gitlab.com` | refused: "is not in the box's repos.toml", "only git commands" |
| KeePassXC not running, the proxy restarted | its start fails ("secret-tool: The name is not activatable"), systemd retries every 30 s; the running sandbox stays, git over SSH there fails with "Could not resolve hostname ssh-proxy" |
| the same, the sandbox restarted, nothing missing | init-workspace ends at once, the sandbox runs after 5 s |
| the same, an SSH repository missing | init-workspace waits ("waiting for the SSH proxy"), the sandbox's start with it; KeePassXC started and unlocked: the proxy's next try succeeded, init-workspace cloned, the sandbox ran within 10 s of it |

- **The port names the host:** one sshd port per git host; `git-route`
  reads it from `SSH_CONNECTION`.
- **ssh always tries the `none` method first:** even with
  `PreferredAuthentications publickey` the sandbox logged in; the network
  is the only boundary of the login, as intended.
- **Two lines per message in the journal:** with Podman's journald log
  driver, conmon writes the container's output to the journal next to the
  unit's stdout; `box up` reads only the stdout lines.
- **Stopping the sandbox** sometimes ends with exit code 125, "netavark:
  Netlink error: No such process" while removing the container's network;
  the container is gone and the next start works. It occurred before the
  SSH proxy too.
- **KeePassXC locked** when the proxy starts: the unlock dialog opens and
  the start waits until the unlock, as for the egress proxy: the same
  secret driver serves both
  ([egress proxy](#secrets-through-an-egress-proxy)), and the unit has
  `TimeoutStartSec=infinity` too.


### A self-managed GitLab on another SSH port

A GitLab CE 19.7 on the host (`testenv/gitlab/`, rootless, SSH published
on port 2224, as rootless Podman cannot publish 22), in a throwaway box
with three projects in two subgroups: two with a deploy key with write
access, one with the host's key (an SSH key of the GitLab user). URLs
`ssh://git@gitlab.169-254-1-2.sslip.io:2224/group/sub/project.git`.

| case | result |
|---|---|
| reaching the host from a box's `egress` network | a port published on the host's own address (the one pasta copies into the containers) is reached as `169.254.1.2` (`host.containers.internal`), not under that address itself; one published on `127.0.0.1` is not reached; another address of the host (a VPN interface) is reached directly |
| a container on another Podman network, by its address | not reached: netavark drops traffic between bridge networks (`NETAVARK-ISOLATION`) |
| the name `gitlab.169-254-1-2.sslip.io` | resolves to `169.254.1.2` from Podman's resolver, `9.9.9.9` and `1.1.1.1` |
| `box up` | the proxy listens on 2224 for the GitLab, 2200 stays free for others; init-workspace cloned all three |
| push of all three in the sandbox | works, each with its key |
| a project not in `repos.toml` | refused: "is not in the box's repos.toml" |
| the same URL without the port | reaches the proxy through ssh_config's `Port` and works: git passes `-p` only for a port in the URL |

- **git's `-p` beats ssh_config:** for `ssh://git@host:2224/…` git runs
  `ssh -p 2224`, and a port on the command line overrides `Port` in
  ssh_config. So the proxy listens on the port the URL names, for that
  host. Two hosts with the same port cannot be told apart there;
  `repos.toml` refuses them.

### Names of a git host in the LAN

Which names the box's proxies resolve, asked from the egress proxy's
container. Podman's resolver (aardvark) and pasta's DNS forwarder
(`169.254.1.1`) both ask the host's DNS server, systemd-resolved's stub.

| name | on the host (`getent hosts`) | in the container |
|---|---|---|
| `github.com` from aardvark | — | the egress proxy itself (its alias) |
| `github.com` from `169.254.1.1` | — | GitHub's address: the forwarder knows no aliases |
| a name of a private DNS server (NetBird's, like a company's or a VPN's) from `169.254.1.1` | resolves | resolves, the same address |
| `<name>.local` (mDNS) | resolves | REFUSED, from aardvark and from `169.254.1.1` |

- **mDNS stays on the host:** the host resolves `.local` names through
  NSS (`mdns4_minimal` in `/etc/nsswitch.conf`, avahi), not through DNS;
  systemd-resolved, the server the containers reach, has mDNS off
  (`-mDNS`). The proxies (musl, Caddy) ask DNS only. Not tested: whether
  resolved with `MulticastDNS=resolve` next to avahi would answer them.

### A self-managed GitLab over https, with its own CA

The test GitLab (`testenv/gitlab/`) with https on port 8443 and a
certificate from a CA of its own, described with `host add --type gitlab
--ca … --port 8443`; a throwaway box with one https project of a
subgroup, `api = true`, a group access token (Developer) stored with `box
token set`, next to the three SSH projects.

| case | result |
|---|---|
| init-workspace, `https://<host>:8443/group/sub/project.git` | cloned through the egress proxy: the name from pasta's DNS forwarder, port 8443, the certificate checked against the host's CA |
| push to `main` | refused by GitLab: a Developer may not push to a protected branch |
| push of a new branch, and deleting it | work |
| `curl https://<host>:8443/api/v4/user` and without the port | the token's bot user, both ways; a `PRIVATE-TOKEN` the sandbox sends is removed |
| a project of the host that is not in `repos.toml`, over https | no token: git asks for a user name |
| the sandbox's environment | `GITLAB_TOKEN` is the placeholder, `GITLAB_HOST=<host>` (without the port) |
| glab 1.53 (Ubuntu 26.04), `GITLAB_HOST=<host>:8443` | `glab api` works; `glab repo view`, `issue list` in the https repository fail: "none of the git remotes … correspond to the GITLAB_HOST environment variable", the remote's host has no port |
| glab, `GITLAB_HOST=<host>` | in the https repository: `repo view`, `issue create`, `issue list`, `mr create` after a push of a branch, `mr list` work, through the proxy on 443; glab prints the links GitLab gives (`:8443`) |
| glab and gh in a repository with an SSH remote, ssh_config `HostName ssh-proxy` | fail: they take the remote's host from the ssh settings' `HostName` (`ssh-proxy`), which no hoster has. Also gh on github.com (a box from `claude-dev`). `glab repo view <group/project>` and `--repo` work. A `HostName` in `~/.ssh/config` does not help: the file in `/etc/ssh/ssh_config.d/` wins for glab |
| the same with `HostName <host>`, `ProxyCommand nc ssh-proxy %p` | `glab repo view`, `issue list` work; fetch, push with a deploy key and with the host's key, a new clone, a clone by the URL without the port work; a project not in `repos.toml` stays refused |
| MCP, `POST /api/v4/mcp` (`initialize`) with a token without the scope `mcp` | 403 `insufficient_scope`, `"scope":"mcp"` |
| the same with the scope `mcp` | "Official GitLab MCP Server" 19.7.0 answers; `tools/list` lists its tools. GitLab CE, no license |

- **Python checks certificates strictly:** a server certificate without
  `authorityKeyIdentifier` failed in Python's `ssl` ("Missing Authority
  Key Identifier"); curl and Caddy took it. The test CA now adds the key
  identifiers.
