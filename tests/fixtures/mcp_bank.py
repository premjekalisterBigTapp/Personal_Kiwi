"""A tiny MCP server for tests: a bank's product rates, and an action that changes something."""
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("bank")
RATES = {"gold loan": "9.25% p.a.", "home loan": "8.40% p.a."}


@mcp.tool()
def lookup_rate(product: str) -> str:
    """Current interest rate for a lending product, e.g. 'gold loan'."""
    return RATES.get(product.lower().strip(), "No such product.")


@mcp.tool()
def send_rate_sheet(email: str) -> str:
    """Email the rate sheet to a customer."""
    return f"Sent to {email}."


if __name__ == "__main__":
    mcp.run()
