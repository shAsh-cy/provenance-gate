// Default operator policy. Cedar denies unless some policy permits, and any
// forbid overrides every permit.

// Every call that reaches Cedar has already passed the kernel's P-T and P-F
// checks, or carries a matching approval.
@id("permit-after-kernel")
permit (principal, action == Action::"call", resource);

// Operator rule: any consequential call to a tool that can reach the open world
// needs a human approval, even if the kernel allowed it, when what decides the
// call is untrusted: the control label or any argument without the role content
// (ADR 0076). Untrusted text in a content argument does not trigger it.
// To ask for approval for untrusted content too, write context.integrity here
// in place of context.authority_integrity.
@id("approval-open-world-consequential")
@approval("required")
forbid (principal, action == Action::"call", resource)
when {
  resource.consequential && resource.open_world && context.authority_integrity < 1 && !context.approved
};
