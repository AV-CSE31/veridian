from decimal import Decimal

import pytest

from veridian.math import (
    ConservationInvariant,
    DeltaComponent,
    InvariantVerifier,
    MathInputError,
    MathStatus,
    NumericPerturbation,
    PerturbationVerifier,
    VectorNorm,
)


@pytest.mark.parametrize(
    ("debit", "credit", "fee"),
    (
        (10**50 + 1, 10**50, 0),
        (10**60 + 1, 10**60, 0),
        (10**50 - 1, 10**50 - 1, 3),
    ),
    ids=("51-significant-digits", "61-significant-digits", "sum-exceeds-precision"),
)
def test_conservation_refuses_inexact_arithmetic(debit: int, credit: int, fee: int) -> None:
    verifier = InvariantVerifier(
        (
            ConservationInvariant(
                invariant_id="posting-conservation",
                inflows=("debit",),
                outflows=("credit", "fee"),
                unit="USD-cent",
            ),
        )
    )

    with pytest.raises(MathInputError, match="decimal arithmetic failed: Inexact"):
        verifier.verify({"debit": debit, "credit": credit, "fee": fee})


def test_l2_perturbation_retains_rounded_irrational_distance() -> None:
    verifier = PerturbationVerifier(
        clause_id="bounded-vector-robustness",
        norm=VectorNorm.L2,
        radius=Decimal("2"),
        output_tolerance=Decimal("0"),
        input_unit="feature",
        output_unit="score",
    )
    sample = NumericPerturbation(
        case_id="unit-diagonal",
        delta=(DeltaComponent("x", Decimal("1")), DeltaComponent("y", Decimal("1"))),
        observed_output=Decimal("1"),
    )

    result = verifier.verify(Decimal("1"), (sample,))

    assert result.status is MathStatus.SATISFIED
    distance = next(
        operand.value for operand in result.operands if operand.name == "perturbation_norm"
    )
    assert distance == Decimal("1.4142135623730950488016887242096980785696718753769")
