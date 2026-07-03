"""PydanticAI verifier agent — Week 6 deliverable.

Input: the fix executed + explicit expected_outcome (stated BEFORE the fix, §8.3).
Output: VerificationResult (passed, evidence, explanation).
Boundary: only allowed to call READ tools. Never trusts the executor's exit code.
"""
