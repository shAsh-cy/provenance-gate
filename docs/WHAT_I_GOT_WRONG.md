# What I got wrong

Predictions made in the build prompt (and by me during the build) that turned out wrong, and what was learned. Seeded during the build; appended as new evidence arrives.

| Prediction | What happened | Learned |
|---|---|---|
| The gateway would be a FastMCP 4 proxy (`create_proxy`) with middleware hooks. | The Phase 0 spike measured FastMCP's proxy adding 3.1 to 5.3 ms at p50 over FastMCP direct; the MCP SDK low-level proxy adds 0.04 to 0.26 ms (ADR 0009). | Measure the framework before building on it; convenience layers in Python can cost more than the whole latency budget. |
| The policy decision cache can be keyed by `(tool_id, arg_labels, pc_or_context_label, principal)`. | P-F depends on recipients, which are argument values, not labels; that key would reuse an allow decision for a different recipient (ADR 0013). | Write down what a decision depends on before choosing a cache key. |
| The fides-gateway wire format can carry our labels. | It has two integrity levels and a reader list with a `public` sentinel, and no confidentiality levels; non-public data with readers ANY would have been encoded as public. Fixed by encoding it as an empty reader list and carrying levels in our own `_meta` key. | Every codec must decode to the most restrictive preimage, and its round-trip property must be tested without our extension key present. |
| The smoke benchmark would run on at least one real model during the build. | No API key was configured and Ollama was not reachable (ADR 0012). All smoke numbers are scripted and labelled so. | A benchmark plan that depends on free quota needs a path that proves the wiring with no quota at all. |
| Playwright's preview port 4173 is free. | Another project's preview server held it. Moved to 4317 and made the port configurable. | Never assume a fixed local port on a shared machine. |
