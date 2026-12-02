import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { resolve } from "node:path";

const require = createRequire(import.meta.url);
const cedar = process.argv[2]
    ? require(resolve(process.argv[2], "nodejs", "cedar_wasm.js"))
    : require("@cedar-policy/cedar-wasm/nodejs");
const policies = { staticPolicies: readFileSync(new URL("./comparison.cedar", import.meta.url), "utf8") };
const cases = JSON.parse(readFileSync(0, "utf8"));

function exactFixtureSum(values) {
    let total = 0;
    for (const value of values) {
        if (!Number.isSafeInteger(value) || !Number.isSafeInteger(total + value)) {
            throw new RangeError("Fixture values must be safe integers");
        }
        total += value;
    }
    return total;
}

const trustedFacts = {
    "payment.conservation": ({ evidence }) => ({ credit_total: exactFixtureSum(evidence.credits_minor) }),
    "payment.rolling_cap": ({ evidence }) => ({ prior_outflow: exactFixtureSum(evidence.outflows_minor) }),
    "deployment.approval_quorum": ({ action, evidence }) => ({
        distinct_reviewers: new Set(
            evidence.approvals
                .filter((approval) => approval.artifact === action.artifact)
                .map((approval) => approval.reviewer),
        ).size,
    }),
    "deployment.error_budget": ({ evidence }) => ({ measured_errors: exactFixtureSum(evidence.errors) }),
    "coding.protected_paths": ({ state, evidence }) => ({
        protected_path_present: evidence.paths.some((path) => path.startsWith(state.protected_prefix)),
    }),
};

const withheldCases = new Set(["deployment.approval_quorum", "coding.test_evidence"]);

const results = Object.fromEntries(cases.map((fixture) => {
    const {id, action, state, evidence} = fixture;
    const computeFacts = Object.hasOwn(trustedFacts, id) ? trustedFacts[id] : undefined;
    const result = cedar.isAuthorized({
        principal: {type: "Agent", id: "synthetic"},
        action: {type: "Action", id},
        resource: {type: "Contract", id},
        context: {proposed: action, state, evidence, facts: computeFacts?.(fixture) ?? {}},
        entities: [],
        policies,
    });
    if (result.type !== "success" || result.response.diagnostics.errors.length > 0) {
        throw new Error(id + " evaluation failed: " + JSON.stringify(result));
    }
    const {decision, diagnostics} = result.response;
    const verdict = decision === "deny" && diagnostics.reason.length === 0 && withheldCases.has(id)
        ? "hold"
        : decision;
    return [id, {
        verdict,
        classification: computeFacts || withheldCases.has(id) ? "needs_custom_code" : "native",
        engine_decision: decision,
    }];
}));

console.log(JSON.stringify({version: cedar.getCedarVersion(), cases: results}));
