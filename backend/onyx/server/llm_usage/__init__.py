"""Fork-owned LLM usage dashboard package.

Phase 1 of the LLM usage dashboard. See
``fork/dev/plans/2026-05-31_llm-usage-tracking-phase1.md``.
"""

from onyx.server.llm_usage.api import admin_router as llm_usage_admin_router

__all__ = ["llm_usage_admin_router"]
