# Clients of the box

Design notes, not built. Editors and agent tools on the workstation
(e.g. VS Code, Orca) install their own server into the sandbox and talk to
it over SSH.

## What the servers can and cannot do

- **Towards the host:** nothing new. The servers run in the sandbox under
  gVisor as the box user, with the coding agent's rights; to reach the
  host they have to break out of gVisor like any other process.
- **Towards the client:** the real risk. The servers live in the home,
  which the agent can write, so a compromised agent can change or replace
  them, and the client then talks to code the agent controls.
  Client–server protocols are no security boundary: Microsoft's Remote-SSH
  documentation warns that a compromised remote can use the connection to
  run code on the local machine. Known ways in VS Code: forwarding ports
  to the client's `localhost` (`remote.autoForwardPorts`), opening URLs,
  extensions that run on the client side. Orca: not checked yet.
- **The forwarded ssh-agent** is the widest way out, but it is SSH, not
  the servers: with `ForwardAgent yes` every process in the box can sign
  with the user's key while connected. It goes once the secrets proxy
  exists (see `secrets.md`).

## Levers, by effect

1. **A small client surface.** A terminal editor in the sandbox (e.g. a
   Neovim setup) leaves only the terminal and `ssh` on the client. What
   remains are terminal escape sequences, chiefly OSC 52, with which the
   box writes into the client's clipboard; turn it off or make the
   terminal ask.
2. **Confine the client itself**, not in a container behind the jump host
   (it would need the SSH key, the most valuable thing, and the desktop's
   display), but in the desktop's own sandbox: Flatpak or bubblewrap. The
   client then sees only its own configuration, not the home, the keys or
   the Secret Service; it keeps the network and the ssh-agent.
3. **Know what each server may ask of its client** and turn off what is
   not needed (VS Code: automatic port forwarding).

## Open

- Orca: what its server can ask of the client (files, ports,
  notifications, commands); whether a Flatpak exists, else bubblewrap.
- Which terminals on the workstations allow OSC 52 writes.
