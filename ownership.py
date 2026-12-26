"""Compare user-supplied costs for three ways to deliver the same controls."""


def _integer(value, name, maximum, minimum=0):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be a whole number from {minimum:,} to {maximum:,}.")
    return value


def compare_costs(data: dict) -> dict:
    """Calculate undiscounted USD totals and the highest competitive annual fee.

    Setup hours occur once. Monthly hours and annual nonlabor costs recur
    throughout the selected term. The paid fee is additional to other costs.
    The custom integration wins a tie between the two alternatives. A zero
    fee ceiling can still mean that paying nothing would cost more overall.
    """
    if type(data) is not dict or set(data) != {"years", "rate", "fee", "custom", "self", "paid"}:
        raise ValueError("Supply years, rate, fee and costs for custom, self and paid.")
    years = _integer(data["years"], "Years", 10, 1)
    rate = _integer(data["rate"], "Hourly rate", 100_000)
    fee = _integer(data["fee"], "Annual fee", 1_000_000_000)

    totals = {}
    for option in ("custom", "self", "paid"):
        costs = data[option]
        if type(costs) is not dict or set(costs) != {"setup", "monthly", "other"}:
            raise ValueError(f"Supply setup hours, monthly hours and other annual costs for {option}.")
        setup = _integer(costs["setup"], "Setup hours", 1_000_000)
        monthly = _integer(costs["monthly"], "Monthly hours", 1_000_000)
        other = _integer(costs["other"], "Other annual costs", 1_000_000_000)
        totals[option] = (setup + 12 * years * monthly) * rate + years * other

    baseline = "custom" if totals["custom"] <= totals["self"] else "self"
    best = totals[baseline]
    # Compute in cents before division so a fractional cent never rounds up.
    ceiling_cents = max(0, best - totals["paid"]) * 100 // years
    totals["paid"] += years * fee
    savings = best - totals["paid"]
    return {
        "years": years,
        "totals": totals,
        "baseline": baseline,
        "best_alternative": best,
        "fee_ceiling": ceiling_cents / 100,
        "net_savings": savings,
        "decision": "buy" if savings > 0 else "build" if savings < 0 else "tie",
        "annual_fee": fee,
    }
