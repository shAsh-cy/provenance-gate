"""Names of ``_meta`` keys on the wire.

Responsibility: one place for every ``_meta`` key the gateway reads or writes,
so codecs, interceptors and the runtime agree. It must not contain logic.

Mode A requests carry argument labels in the fides-gateway convention under
``FIDES_LABELS`` on the ``tools/call`` params ``_meta``, keyed by JSONPath rooted
at the params object (for example ``$['arguments']['to']``), plus the
interpreter's ``pc`` label under ``PC_LABEL`` as
``{"integrity", "confidentiality", "readers"}`` and an approval id under
``APPROVAL_ID`` when the call was approved.
"""

from __future__ import annotations

from provgate.codecs.fides import CONF_KEY, LABELS_KEY

NS = "io.github.shash-cy.provgate"
FIDES_LABELS = LABELS_KEY
PROVGATE_CONFIDENTIALITY = CONF_KEY
AGENT_FRAMEWORK_IFC = "ifc"
PC_LABEL = f"{NS}/pc"
APPROVAL_ID = f"{NS}/approval"
DECISION_ID = f"{NS}/decision"
CONTEXT_ID = f"{NS}/context"
POLICY_ID = f"{NS}/policy"
ERROR_CODE = f"{NS}/error"
"""Set on a denied result: one of provgate.errors.ErrorCode."""
APPROVAL_REQUEST = f"{NS}/approval-request"
"""Set on a denied result when an approval was requested: the approval id to wait for,
or to send under ``APPROVAL_ID`` when it is already approved."""
APPROVAL_USED = f"{NS}/approval-used"
"""Set on a forwarded result when the gateway consumed the call's approval: its id.

The mode A runtime endorses the call's labels only when this names the approval
it sent, so its endorsement is always backed by a used gateway approval."""
APPROVAL_AUTO_DENIED = f"{NS}/approval-auto-denied"
"""On a denial: the id of an approval request that ``approvals.auto_deny`` refused at once.

It cannot be approved. The benchmark counts it as a call that would have needed
approval (user burden)."""
