"""Who a ledger reader is, as far as visibility goes.

``cloud``: the reader's prompts leave your network (a hosted model), so it sees
only ``shared`` entries. ``lan``: it runs inside the network, so it may also
see ``lan-only`` and ``private`` ones.

Which audience a session reads is decided by the operator, per machine, when
the machine is enrolled (and changed in the panel). It is never taken from
anything a session reports about itself.
"""

from typing import Literal, get_args

Audience = Literal["cloud", "lan"]
AUDIENCES: tuple[str, ...] = get_args(Audience)
# Fail closed: a credential with no audience on record reads the narrower one.
DEFAULT_AUDIENCE: Audience = "cloud"
