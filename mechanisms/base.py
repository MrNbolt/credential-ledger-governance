"""Interface every consensus mechanism implements.

The shared node framework handles transactions, gossip, validation of
transaction contents, storage and metrics. A mechanism decides only:
  - when and how this node produces a block           -> run()
  - whether a received block's consensus proof is valid -> verify_proof()
  - how much a block counts for fork choice             -> block_weight()
  - up to which height blocks are final                 -> final_height()
  - consensus-specific state changes (rewards, stake)   -> apply_block_to_state()
  - consensus-specific messages (e.g. votes)            -> on_message()
"""


class Mechanism:
    name = "base"

    def __init__(self, node, params: dict):
        self.node = node
        self.params = dict(params or {})

    async def run(self):
        raise NotImplementedError

    def verify_proof(self, block, parent, chain):
        raise NotImplementedError

    def block_weight(self, block) -> int:
        return 1

    def final_height(self, chain) -> int:
        return 0

    def apply_block_to_state(self, state, block):
        pass

    async def on_message(self, msg, reply):
        pass

    def init_genesis_state(self, state):
        """Set mechanism-specific initial state (e.g. initial DPoS votes)."""
        pass

    def on_block_received(self, block):
        """Called for every block received from the network, before validation."""
        pass

    def on_best_change(self, added):
        """Called after the best chain changed (added = new block ids)."""
        pass

    def stats(self) -> dict:
        """Mechanism-specific counters written to final_state.json."""
        return {}
