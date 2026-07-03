"""PydanticAI planner agent — Week 4 deliverable.

Input: user's goal, memory context, current observations (§8.1).
Output: InvestigationPlan (ordered read-tool calls) + Hypothesis.
Boundary: the Planner NEVER calls a tool itself — it only emits plans.
"""
