"""Analytic bounds over the full AgentDojo benchmark, computed without a model.

Responsibility: derive a plan DSL program from each user task's ground truth
(``derive``), run it through the production gateway in mode A with an honest
scripted parser and the ground-truth calls in mode B (the policy ceiling),
and search for parser outputs that reach each injection goal in mode A (the
worst-case parser). ``replay.attack_replay`` returns a reaching assignment
with its trace. ADR 0068 states the rules. Nothing here calls a model, and
nothing here may be reported as a model measurement.
"""
