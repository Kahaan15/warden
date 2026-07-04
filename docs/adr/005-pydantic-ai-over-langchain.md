# ADR 005: PydanticAI over LangChain/LlamaIndex

## Context

Warden's agentic reasoning layer requires a framework that can handle structured generation (LLM calls returning validated output schemas) for the Planner, Verifier, and Reporter. Traditional frameworks like LangChain, LlamaIndex, or CrewAI provide extensive pre-built abstractions, agent definitions, and tool integration interfaces. However, Warden's design emphasizes:
1. **Tool Registry Isolation** (§10.2): No agent should ever touch infrastructure directly or execute tools dynamically. Tools are registered explicitly in an allowlist.
2. **Minimal, Auditable abstractions**: Minimizing runtime layers so the application is boring, easy to debug, and deterministic (§1.3.6).
3. **Robust type validation**: Integrating natively with Pydantic v2 schemas at validation boundaries.

## Decision

We chose **PydanticAI** as the core agent framework.

Ollama (specifically `qwen2.5:7b`) remains our default local LLM provider. PydanticAI is configured to talk to Ollama via its compatible `OpenAIChatModel` and `OpenAIProvider` interface.

## Consequences

1. **Structured Outputs**: PydanticAI natively integrates with Pydantic v2. When specifying a schema like `PlannerResponse` as the `result_type`, PydanticAI generates JSON schemas, invokes the LLM, and validates the output. If validation fails, it handles the retry logic internally, feeding the error back to the model.
2. **Lean Dependency Graph**: We avoid importing massive framework graphs (like LangChain) which slow down startup times, complicate type check compilation, and inject complex callback tracking systems.
3. **Decoupled execution**: PydanticAI is only used inside the agent wrapper (`PlannerAgent`). The agent produces plans but never calls tools itself, satisfying the Planner safety boundary (§8.1).
4. **Provider Flexibility**: Swapping to OpenAI, Anthropic, or Gemini in production is a single environment config change away, without modifying any agent code.
