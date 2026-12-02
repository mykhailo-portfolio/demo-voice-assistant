"""The prompt may only name tools that exist."""

import re

from app import agent, tools


def test_prompt_mentions_only_registered_tools():
    words = set(re.findall(r"\b[a-z]+(?:_[a-z]+)+\b", agent.INSTRUCTIONS))
    named = {w for w in words if w in tools.REGISTRY or w.endswith(("_contact", "_draft", "_task", "_match"))}
    assert named <= set(tools.REGISTRY), named - set(tools.REGISTRY)
