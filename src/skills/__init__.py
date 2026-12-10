"""Enterprise Skill Center core (Phase 3.1).

Public surface:

- :class:`SkillDefinition` / :class:`SkillStep` — versioned declarative contract
- :class:`SkillRegistry` — register / publish / deprecate / disable versions
- :class:`CapabilityRegistry` — named providers that skills execute
- :class:`SkillEngine` — validate, authorize, approval-gate, execute, audit
- :class:`BlockingApprovalGate` — safe default until Phase 4 approvals exist
"""

from __future__ import annotations

from src.skills.approval import (
    AllowAllApprovalGate,
    ApprovalDecision,
    ApprovalGate,
    ApprovalRequest,
    BlockingApprovalGate,
    StaticApprovalGate,
)
from src.skills.capabilities import (
    CallableCapabilityProvider,
    CapabilityProvider,
    CapabilityRegistry,
    ToolCapabilityProvider,
)
from src.skills.engine import SkillEngine
from src.skills.errors import (
    SkillApprovalRequired,
    SkillDependencyError,
    SkillDisabledError,
    SkillError,
    SkillNotFoundError,
    SkillPermissionError,
    SkillValidationError,
)
from src.skills.models import (
    CapabilityResult,
    SkillDefinition,
    SkillRunResult,
    SkillStep,
    SkillStepResult,
)
from src.skills.registry import SkillRegistry
from src.skills.validation import check_schema, validate_inputs

__all__ = [
    "AllowAllApprovalGate",
    "ApprovalDecision",
    "ApprovalGate",
    "ApprovalRequest",
    "BlockingApprovalGate",
    "CallableCapabilityProvider",
    "CapabilityProvider",
    "CapabilityRegistry",
    "CapabilityResult",
    "SkillApprovalRequired",
    "SkillDefinition",
    "SkillDependencyError",
    "SkillDisabledError",
    "SkillEngine",
    "SkillError",
    "SkillNotFoundError",
    "SkillPermissionError",
    "SkillRegistry",
    "SkillRunResult",
    "SkillStep",
    "SkillStepResult",
    "SkillValidationError",
    "StaticApprovalGate",
    "ToolCapabilityProvider",
    "check_schema",
    "validate_inputs",
]
