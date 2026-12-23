"""A pretend agent with one risky tool. No money moves.

    quoravolt init --channel telegram   (once)
    python examples/refund_agent.py
"""
from quoravolt import NotAllowed, guard


@guard
def create_refund(customer: str, amount: float) -> str:
    return f"Refunded ${amount:,.2f} to {customer} (pretend)"


if __name__ == "__main__":
    print("The agent wants to refund $1,200. Answer in your chat app...", flush=True)
    try:
        print(create_refund("Sam", amount=1200))
    except NotAllowed as refusal:
        print(refusal)
