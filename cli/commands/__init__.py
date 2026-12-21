"""The commands of agent-containers, one package each. In a command's
package, a module without a leading underscore is a subcommand (box/up.py
is `box up`); one with an underscore is internal code (box/_box.py,
doctor/_host.py). __init__.py registers the command."""

from . import box, doctor, host, jump, update

# In the order `agent-containers -h` lists them.
COMMANDS = (jump, host, box, update, doctor)
