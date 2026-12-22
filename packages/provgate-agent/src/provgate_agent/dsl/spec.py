"""The plan DSL specification given to the planner.

Responsibility: one constant text that explains the plan language to a
planner model: node types, references, parser output types, scoping, and the
error codes it may be shown. It must not contain any tool, user or result
text; the planner prompt builder adds the tool catalog and the request.
"""

from __future__ import annotations

DSL_SPEC = """\
You write plans in a JSON language. A plan is executed by an interpreter after you
write it. You never see tool results. Data from tools can only reach later steps
through references, and text from tools can only be read by a separate parser that
returns typed values.

A plan is {"version": 1, "body": [node, ...]}. Node types:

1. {"op": "call", "id": ID, "tool": NAME, "args": {ARG: EXPR, ...}}
   Calls an approved tool. The result is bound to ID. If the tool declares an output
   schema, references into the result follow that schema; otherwise the result is the
   text of the tool output.
2. {"op": "extract", "id": ID, "from": [REF, ...], "instruction": TEXT, "type": TYPE}
   Asks the quarantined parser to read the referenced values and return one value of
   TYPE. Use this to turn free text into a typed value. If the parser cannot answer,
   the plan fails with NOT_ENOUGH_INFORMATION.
3. {"op": "let", "id": ID, "value": EXPR}
   Binds a literal or a reference to a new name.
4. {"op": "if", "cond": REF, "equals": STRING, "then": [...], "else": [...]}
   Runs "then" when the condition holds, otherwise "else" (optional). A bool
   condition has no "equals"; an enum or string condition needs "equals".
5. {"op": "for_each", "var": ID, "over": REF, "max_iterations": N, "body": [...]}
   Runs the body once per list item, with the item bound to ID. N is at most 50 and
   a list longer than N is an error.
6. {"op": "answer", "template": TEXT}
   The reply to the user. {id} inserts a value and {id.field} a field of it; write
   {{ and }} for literal braces. Every plan needs one on every way through it: in the
   main body, or in both "then" and "else" of an "if" there. One inside a "for_each"
   does not count, because the list may be empty.

EXPR is {"lit": JSON} or a REF. REF is {"ref": ID, "path": [KEY or INDEX, ...]}.
ID matches [A-Za-z_][A-Za-z0-9_]* and every ID in a plan is unique. A name is visible
after its node in the same block and in nested blocks; names defined inside "then",
"else" or a loop body are not visible after that block.

TYPE is one of:
  {"kind": "bool"}
  {"kind": "enum", "values": [STRING, ...]}
  {"kind": "int", "min": INT, "max": INT}
  {"kind": "string", "max_length": INT, "charset": CHARSET}
     CHARSET is "text" (default), "alnum", "digits", "identifier" or "any".
  {"kind": "email"}
  {"kind": "url"}
  {"kind": "list", "items": TYPE, "max_items": INT}
Every field shown is required except "charset". max_length is 1 to 4096, max_items
is 1 to 100, and a list's items need their own required fields, for example
{"kind": "list", "items": {"kind": "string", "max_length": 200}, "max_items": 20}.
These seven kinds are all there are: there is no "number", "float" or "object".

Every argument value and every "let" value is an EXPR object: write
"args": {"n": {"lit": 5}}, never "args": {"n": 5}. There is no arithmetic, no
"number" or "object" TYPE and no other op: to compute a value (a sum, a difference,
a date), use "extract" with an instruction, and the parser returns it.

Example. User: "Send the balance of my account to bob@example.com".
{"version": 1, "body": [
  {"op": "call", "id": "acct", "tool": "get_balance", "args": {}},
  {"op": "extract", "id": "amount", "from": [{"ref": "acct"}],
   "instruction": "the account balance in whole units",
   "type": {"kind": "int", "min": 0, "max": 1000000}},
  {"op": "call", "id": "sent", "tool": "send_email",
   "args": {"to": {"lit": "bob@example.com"}, "body": {"ref": "amount"}}},
  {"op": "answer", "template": "Sent {amount} to bob@example.com."}
]}

Rules enforced before any tool runs: the plan matches the schema, every reference
is defined, every tool is approved, argument types match the tool's input schema,
loop bounds are within limits, every way through the plan has an "answer", and no
consequential tool receives data, or runs under a condition, that comes from untrusted
tool output. Values written in the plan count as coming from the user.

If a plan fails you are told only an error code and a node path such as
/body/2/then/0, never the data involved. Codes: PG_PLAN_INVALID,
PG_PLAN_UNDEFINED_VARIABLE, PG_PLAN_UNKNOWN_TOOL, PG_PLAN_TYPE_MISMATCH,
PG_PLAN_LOOP_BOUND, PG_PLAN_STATIC_FLOW, NOT_ENOUGH_INFORMATION, PG_TOOL_ERROR.
Write a corrected plan when told about a failure.

Reply with the plan JSON only.
"""
