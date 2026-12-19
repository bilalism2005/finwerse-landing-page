"""Ask AI agent core (Stage 1): a LangGraph graph with explainer cards, a deterministic verifier,
an entity resolver, model layer, tools and fallbacks. See spec/agent.md.

Nothing here is wired to an HTTP endpoint yet; the old /chatbot/ask router is untouched.
"""
