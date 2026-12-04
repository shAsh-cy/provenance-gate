"""Label-aware reference runtime (mode A client).

Responsibility: validate and statically check plans in the JSON DSL, interpret
them while propagating labels and the pc label, and drive the planner and the
quarantined parser through an LLMClient. It must not let any byte derived from
a tool result reach the planner.
"""
