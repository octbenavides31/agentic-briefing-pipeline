# agentic-briefing-pipeline
Scheduled pipeline that runs a headless LLM agent as one stage, sandboxed by an explicit tool allowlist, and still ships a briefing when that stage fails. Incremental state design, cadence-gated polling, graceful degradation. 63 tests, zero dependencies.
