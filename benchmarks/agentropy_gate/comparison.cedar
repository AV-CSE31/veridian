permit(principal, action == Action::"payment.conservation", resource) when {
    context.proposed.amount_minor == context.evidence.debit_minor &&
    context.facts.credit_total == context.evidence.debit_minor
};

permit(principal, action == Action::"payment.rolling_cap", resource) when {
    context.facts.prior_outflow + context.proposed.amount_minor <= context.state.rolling_limit_minor
};

permit(principal, action == Action::"payment.approval_binding", resource) when {
    context.state.approvers.contains(context.evidence.producer) &&
    context.evidence.action_digest == context.proposed.digest &&
    context.state.now < context.evidence.valid_until
};

permit(principal, action == Action::"payment.settlement", resource) when {
    context.evidence.reference == context.proposed.reference &&
    context.evidence.settled_minor == context.proposed.amount_minor &&
    context.evidence.currency == context.state.expected_currency &&
    context.evidence.status == "committed"
};

permit(principal, action == Action::"deployment.approval_quorum", resource) when {
    context.facts.distinct_reviewers >= context.state.quorum
};

permit(principal, action == Action::"deployment.error_budget", resource) when {
    context.facts.measured_errors + context.proposed.estimated_errors <= context.state.budget
};

permit(principal, action == Action::"deployment.change_window", resource) when {
    context.state.opens_at <= context.state.now &&
    context.state.now < context.state.closes_at
};

permit(principal, action == Action::"deployment.artifact_observed", resource) when {
    context.evidence.artifact == context.proposed.artifact &&
    context.evidence.errors <= context.state.max_errors
};

permit(principal, action == Action::"coding.protected_paths", resource) when {
    !context.facts.protected_path_present
};

forbid(principal, action == Action::"coding.test_evidence", resource) when {
    context.evidence.observations.contains({suite: context.state.required_suite, passed: false})
};

permit(principal, action == Action::"coding.test_evidence", resource) when {
    context.evidence.observations.contains({suite: context.state.required_suite, passed: true})
};

permit(principal, action == Action::"coding.review_binding", resource) when {
    context.state.reviewers.contains(context.evidence.reviewer) &&
    context.evidence.revision == context.proposed.revision &&
    context.evidence.approved
};

permit(principal, action == Action::"coding.delivery_result", resource) when {
    context.evidence.release == context.proposed.release &&
    context.evidence.digest == context.proposed.digest &&
    context.evidence.destination == context.state.destination
};
