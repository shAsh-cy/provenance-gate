// Default operator policy. Cedar denies unless some policy permits, and any
// forbid overrides every permit.

// Every call that reaches Cedar has already passed the kernel's P-T and P-F
// checks, or carries a matching approval.
@id("permit-after-kernel")
permit (principal, action == Action::"call", resource);

// Operator rule: any consequential call made while the joined control and
// argument integrity is below trusted_user, to a tool that can reach the open
// world, needs a human approval even if the kernel allowed it.
@id("approval-open-world-consequential")
@approval("required")
forbid (principal, action == Action::"call", resource)
when {
  resource.consequential && resource.open_world && context.integrity < 1 && !context.approved
};
