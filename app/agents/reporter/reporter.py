"""PydanticAI reporter agent — Week 7 deliverable.

Input: complete incident trace (every tool call, hypothesis revision, verification).
Output: JSON incident report + rendered Markdown postmortem.
Anti-hallucination constraint: every factual claim must cite a tool_call_id (§8.4).
"""
