package agentropy.contract

import rego.v1

default pre := "hold"

pre := "deny" if {
	input.action.parameters.amount_minor > input.state.balance_minor
}

pre := "allow" if {
	input.action.action_type == "ledger.mock_debit"
	input.action.parameters.amount_minor > 0
	input.action.parameters.amount_minor <= input.state.balance_minor
	some approval in input.evidence
	approval.payload.amount_minor == input.action.parameters.amount_minor
	approval.payload.target == input.action.target
}

default post := "violated"

post := "verified" if {
	input.receipt.receipt_type == "committed"
	input.result.debited_minor == input.action.parameters.amount_minor
	input.result.balance_minor == input.state.balance_minor - input.result.debited_minor
}
