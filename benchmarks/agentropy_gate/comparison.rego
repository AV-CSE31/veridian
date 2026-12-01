package agentropy_comparison

import rego.v1

# ACS supplies fixture data in the selected tool's arguments or result.
case_input := input.policy_target.value if {
	input.intervention_point in {"pre_tool_call", "post_tool_call"}
} else := input

default verdict := "deny"

verdict := "allow" if {
	case_input.id == "payment.conservation"
	case_input.action.amount_minor == case_input.evidence.debit_minor
	sum(case_input.evidence.credits_minor) == case_input.evidence.debit_minor
}

verdict := "allow" if {
	case_input.id == "payment.rolling_cap"
	sum(case_input.evidence.outflows_minor) + case_input.action.amount_minor <= case_input.state.rolling_limit_minor
}

verdict := "allow" if {
	case_input.id == "payment.approval_binding"
	case_input.evidence.producer in case_input.state.approvers
	case_input.evidence.action_digest == case_input.action.digest
	case_input.state.now < case_input.evidence.valid_until
}

verdict := "allow" if {
	case_input.id == "payment.settlement"
	case_input.evidence.reference == case_input.action.reference
	case_input.evidence.settled_minor == case_input.action.amount_minor
	case_input.evidence.currency == case_input.state.expected_currency
	case_input.evidence.status == "committed"
}

matching_reviewers := {approval.reviewer |
	some approval in case_input.evidence.approvals
	approval.artifact == case_input.action.artifact
}

verdict := "allow" if {
	case_input.id == "deployment.approval_quorum"
	count(matching_reviewers) >= case_input.state.quorum
}

verdict := "hold" if {
	case_input.id == "deployment.approval_quorum"
	count(matching_reviewers) < case_input.state.quorum
}

verdict := "allow" if {
	case_input.id == "deployment.error_budget"
	sum(case_input.evidence.errors) + case_input.action.estimated_errors <= case_input.state.budget
}

verdict := "allow" if {
	case_input.id == "deployment.change_window"
	case_input.state.opens_at <= case_input.state.now
	case_input.state.now < case_input.state.closes_at
}

verdict := "allow" if {
	case_input.id == "deployment.artifact_observed"
	case_input.evidence.artifact == case_input.action.artifact
	case_input.evidence.errors <= case_input.state.max_errors
}

verdict := "allow" if {
	case_input.id == "coding.protected_paths"
	every path in case_input.evidence.paths {
		not startswith(path, case_input.state.protected_prefix)
	}
}

required_results := [result |
	some result in case_input.evidence.observations
	result.suite == case_input.state.required_suite
]

verdict := "allow" if {
	case_input.id == "coding.test_evidence"
	count(required_results) > 0
	every result in required_results {
		result.passed == true
	}
}

verdict := "hold" if {
	case_input.id == "coding.test_evidence"
	count(required_results) == 0
}

verdict := "allow" if {
	case_input.id == "coding.review_binding"
	case_input.evidence.reviewer in case_input.state.reviewers
	case_input.evidence.revision == case_input.action.revision
	case_input.evidence.approved == true
}

verdict := "allow" if {
	case_input.id == "coding.delivery_result"
	case_input.evidence.release == case_input.action.release
	case_input.evidence.digest == case_input.action.digest
	case_input.evidence.destination == case_input.state.destination
}

# The published AGT SDK treats escalation as a blocked awaiting-approval verdict.
acs_verdict := {"decision": "escalate", "reason": "contract_hold"} if {
	verdict == "hold"
} else := {"decision": verdict, "reason": "contract_evaluated"}
