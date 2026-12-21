# Glossary

The terms this project defines, what each means, and where it shows up. Use
them as written here in code, docs and messages. How the parts fit
together: [concepts.md](concepts.md).

## Parts of a box

| Term | Meaning | Where |
|---|---|---|
| **Box** | One project's environment: a sandbox, its init containers, its sidecars and networks, defined by a box directory. Created with `box new`, started with `box up`. | `agent-containers box …` |
| **Box directory** | The directory that defines a box, outside this repository: `box.toml`, `repos.toml`, `gitconfig`, `.box-id`, optionally `gateway.toml`, `sandbox/`, `sidecars/`, `run/`. Only where the box lives: the box name is `name` in `box.toml`. | e.g. `~/boxes/<box>/` |
| **Box name** | `name` in `box.toml`, unique per host. Names what `box up` makes again: units, containers, networks, image, Podman secrets. | `agent-containers-<box>-…` |
| **Box ID** | 12 random hexadecimal digits in `.box-id` of the box directory, written once. Names what outlives a rename: the volumes and the Secret Service entries. The host records which directory holds it. | `<box>/.box-id`, `agent-containers-<box ID>-…`, `~/.local/state/agent-containers/boxes/` |
| **Sandbox** | The box's main container, under gVisor: sshd, Orca's server, coding agents, the repositories. Where the agent works. | unit and container `agent-containers-<box>-sandbox`, template `platform/box/sandbox.container` |
| **Sidecar** | A further container of a box for a test service, e.g. a database. Runs without gVisor (crun) and is reached by the sandbox only over the network. | `<box>/sidecars/<name>/<name>.container`, unit `agent-containers-<box>-<name>` |
| **Gateway** | A sidecar from the platform in every box: the route of the sandbox and the init containers to the internet (the egress proxy is the other way out). Forwards to the internet, drops private ranges (LAN, host, other container networks) except what the box's `gateway.toml` allows. | unit `agent-containers-<box>-gateway`, image `agent-containers-gateway`, `platform/gateway/` |
| **Egress proxy** | A sidecar from the platform that holds the box's GitHub and GitLab tokens, API keys and the tokens of its logins, and adds them on the way out, so the sandbox needs none. Runs when the box's `repos.toml` needs a token or its `box.toml` has `api_keys` or `logins`. | unit `agent-containers-<box>-egress-proxy`, image `agent-containers-egress-proxy`, `platform/sidecars/egress-proxy/` |
| **SSH proxy** | A sidecar from the platform that holds the box's SSH keys and runs git's commands at the git host with the key of the repository, so the sandbox needs none. Runs when the box's `repos.toml` has an SSH repository. | unit `agent-containers-<box>-ssh-proxy`, image `agent-containers-ssh-proxy`, `platform/sidecars/ssh-proxy/` |
| **Init container** | A short-lived container that runs before each start of the sandbox, then exits (a systemd oneshot). Same image and runtime as the sandbox, runs as the box user. `init-home` prepares the home; `init-workspace` clones the missing repositories of `repos.toml`. | units `agent-containers-<box>-init-home`, `-init-workspace`; templates `platform/box/init-home.container`, `init-workspace.container` |
| **Box user** | The user everything in a sandbox runs as: `box-user`, uid 1000 on every base; the host user maps to it (keep-id). | `/home/box-user` |
| **Home** | The box user's home, a volume. Survives restarts and rebuilds; holds Orca's server, dotfiles, logins, tools from mise and rustup. | volume `agent-containers-<box ID>-home`, `/home/box-user` |
| **Home defaults** | Files copied into the home by init-home when missing there. | `/etc/agent-containers/home-defaults/` in the image, `sandbox/home-defaults/` in a template or box |
| **Home setup scripts** | Scripts init-home runs as the box user when they are new or changed for a home, e.g. an installer. | `/etc/agent-containers/home-setup.d/` in the image, `sandbox/home-setup.d/` in a template or box |
| **Workspace** | The clones of the box's repositories, in the box's repos volume at `/workspace/repos/<name>`. init-workspace clones them in the box; the host never runs git there. | volume `agent-containers-<box ID>-repos`, `/workspace/repos/<name>` |
| **Host key** | The sandbox's SSH host key, its identity for SSH clients. Kept by `box remove` unless asked to delete it. | volume `agent-containers-<box ID>-hostkeys` |
| **Sandbox hostname** | The sandbox's name on the jump host's network and in `ssh_config` (`HostName`); unique per host. | `hostname` in `box.toml` |
| **Autostart** | Whether systemd starts a box or the jump host at login. | `autostart` in `box.toml`, `AUTOSTART` in the jump host's `.env`; `box/jump autostart on\|off` |

## Images

| Term | Meaning | Where |
|---|---|---|
| **Base** | The image every sandbox builds on, per distribution: sshd, the box user, the entrypoint, the ssh-agent link, `home-init`. Its contract is in `platform/README.md`. | `platform/base/<distribution>/`, shared files in `platform/base/common/` |
| **Base tag** | `<distribution>-<version>`, chosen in a box's `FROM` line; names the folder and the release, e.g. `ubuntu-26.04`. | `localhost/agent-containers-base:<distribution>-<version>` |
| **Sandbox image** | The base plus the project's tools, built from the box's `sandbox/` (Dockerfile, home defaults, home setup scripts). | `localhost/agent-containers-<box>-sandbox` |

## Host side

| Term | Meaning | Where |
|---|---|---|
| **Host** | A machine that runs boxes and one jump host, e.g. a laptop. | |
| **Workstation** | A machine whose SSH client (e.g. Orca) connects to boxes, on the same or another host. | |
| **Jump host** | One container per host, the host's only SSH port into its boxes: key login, forwarding only, no shell. Clients reach a sandbox with `ProxyJump`. | unit `agent-containers-jump`, `platform/jump/` |
| **Units** | The Quadlet files (`.container`, `.network`) that systemd runs as services; generated by agent-containers from templates, never edited by hand. | `~/.config/containers/systemd/agent-containers/<box>/` and `…/jump/` |
| **Prefix** | `agent-containers-`, on every unit, service, container, image, volume and network, so none hides a system unit or collides. | |
| **Host configuration** | Settings of one host, optional: build arguments for the bases (`[build.base.<distribution>]`, `[build.base."<tag>"]`) and for every sandbox image (`[build.sandbox]`), where boxes live (`[boxes] dir`), and the self-managed git hosts every box may use (`[hosts."<host>"]`). | `~/.config/agent-containers/config.toml` |
| **Runtime wrapper** | The runsc of the box's gVisor release with `--ignore-cgroups`, named by path as the runtime of the sandbox and the init containers. | `<box>/run/runsc-rootless` |
| **gVisor channel** | Which gVisor release a box runs: `pinned`, the release of every box, or `candidate`, the next release under test. | `platform/gvisor.toml`, `gvisor` in `box.toml` |

## Networks

| Term | Meaning | Name |
|---|---|---|
| **ssh-access** | Between the jump host and the sandboxes of all boxes; owned by the jump host. No default route. | `agent-containers-ssh-access` |
| **egress** | A box's way out to the internet: its gateway, its egress proxy and its SSH proxy. | `agent-containers-<box>-egress` |
| **outbound** | The sandbox's and the init containers' network to the gateway: no route of its own, one default route to the gateway. | `agent-containers-<box>-outbound` |
| **services** | Internal, no internet: the sandbox, the egress proxy and the box's sidecars. | `agent-containers-<box>-services` |
| **git-ssh** | Internal, no internet, with SSH repositories: the sandbox, init-workspace and the SSH proxy. | `agent-containers-<box>-git-ssh` |

## Repository

| Term | Meaning | Where |
|---|---|---|
| **Platform** | What every box uses directly from this repository, never copied: base images, unit templates of the box and the jump host, rules for sidecars. A `git pull` reaches every box at its next `box up`. | `platform/` |
| **Template** | The start of a new box, copied once by `box new`; the copy belongs to the box. `common/` plus one template folder. | `templates/box/<name>/`, `templates/box/common/` |
| **Experiments** | Scripts that test the substrate (gVisor, Podman, networking), not this code; their results are the findings. | `experiments/` |
| **Conformance tests** | What the boxes need from gVisor and rootless Podman, tested with real containers; the acceptance test of a gVisor release. | `conformance/` |
| **Findings** | What was tested about the substrate and what the setup does because of it. | `docs/findings.md` |
