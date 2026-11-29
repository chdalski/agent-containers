"""The commands of agent-containers, one module or package each, as typed:
a command with subcommands is a package (one module per subcommand, shared
code in _<command>.py), a command without is a module."""

from . import box, jump

# In the order `agent-containers -h` lists them.
COMMANDS = (jump, box)
