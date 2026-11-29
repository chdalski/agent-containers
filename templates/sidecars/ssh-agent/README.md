# ssh-agent for git over SSH (sketch)

For hosters that take git only over SSH, and for deploy keys instead of
tokens: a sidecar holds the key in its `ssh-agent`, bound to the remote's
host (`ssh-add -h`), and offers the agent on a TCP port of the `services`
network; the sandbox turns that into a local `SSH_AUTH_SOCK` with
`socat`. The sandbox can push to that host and nowhere else, and cannot
sign other data. It needs no way out (no `egress` network).

Tested as [experiments/ssh-agent-sidecar.sh](../../../experiments/ssh-agent-sidecar.sh),
not as a sidecar unit of a box; results in
[docs/findings.md](../../../docs/findings.md#git-over-ssh-through-an-agent-in-a-sidecar).
The pieces, as the experiment has them:

- **Key:** the private key in the Secret Service
  (`secret-tool store … < key` keeps it byte for byte), as a Podman secret
  through `platform/host/secret-service-driver.sh`, `type=env`.
- **Sidecar start:** move the variable into a shell variable, unset it,
  start `ssh-agent -a /tmp/agent.sock`, pipe the key into
  `ssh-add -h <host> -`, then `exec socat TCP-LISTEN:7000,fork,reuseaddr
  UNIX-CONNECT:/tmp/agent.sock`. Then the key is in no file and in no
  environment, only in the agent.
- **Host key:** `ssh-add -h` takes it from `known_hosts`. Without a way
  out the sidecar cannot `ssh-keyscan`: mount a `known_hosts` with the
  remote's host key (for GitHub: its published keys).
- **Sandbox:** `socat UNIX-LISTEN:/tmp/agent.sock,fork TCP:<sidecar>:7000`
  and `SSH_AUTH_SOCK=/tmp/agent.sock`.

Missing before this becomes a sidecar unit:

- **An image:** the sidecar needs `openssh-client` and `socat`, and without
  a way out it cannot install them at start. `agent-containers` pulls
  sidecar images (`Image=`), it does not build them.
- **The bridge in the sandbox:** something that starts `socat` once per
  sandbox and sets `SSH_AUTH_SOCK` for SSH sessions, in place of the
  forwarded agent that `ssh-agent-sock.sh` links today.
