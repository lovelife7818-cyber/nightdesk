"""NightDesk — an inbox agent you can walk away from.

Safety core (Agent A): configuration, audit trace, policy engine,
injection firewall, and the model adapter (mock + live).
"""

from .config import Config, load_config
from .firewall import FirewallResult, is_hostile, scan
from .llm import LLMError, LiveLLM, MockLLM
from .policy import Action, Policy
from .trace import TraceWriter

__all__ = [
    "Config",
    "load_config",
    "Policy",
    "Action",
    "TraceWriter",
    "MockLLM",
    "LiveLLM",
    "LLMError",
    "FirewallResult",
    "scan",
    "is_hostile",
]
