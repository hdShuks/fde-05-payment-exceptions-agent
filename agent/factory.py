from __future__ import annotations

import os

from .memory import CaseMemory
from .orchestrator import Orchestrator
from .planner import LLMPlanner, PlaybookPlanner
from .tools import Toolbox


def build(memory_path: str = ":memory:") -> Orchestrator:
    toolbox = Toolbox()
    if os.getenv("ANTHROPIC_API_KEY") and os.getenv("ANTHROPIC_MODEL"):
        planner = LLMPlanner([t.schema() for t in toolbox.tools.values()])
    else:
        planner = PlaybookPlanner()
    return Orchestrator(planner, toolbox, CaseMemory(memory_path))
