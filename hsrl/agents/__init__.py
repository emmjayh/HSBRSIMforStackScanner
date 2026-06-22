"""HSRL AI Agents."""

__all__ = ["BeamSearchAgent", "NNMCTSAgent"]


def __getattr__(name):
    if name == "BeamSearchAgent":
        from hsrl.agents.mcts_agent import BeamSearchAgent

        return BeamSearchAgent
    if name == "NNMCTSAgent":
        from hsrl.agents.nn_mcts_agent import NNMCTSAgent

        return NNMCTSAgent
    raise AttributeError(f"module 'hsrl.agents' has no attribute {name!r}")
