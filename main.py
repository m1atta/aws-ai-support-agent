"""
Customer Support AI Agent
=========================
An e-commerce customer support agent built with the Strands SDK and deployed
to Amazon Bedrock AgentCore Runtime.

Capabilities:
  - Order tracking and refunds through AgentCore Gateway (MCP)
  - Product and policy answers from a Bedrock Knowledge Base (RAG)
  - Long-term, cross-session memory through AgentCore Memory
  - Exact loyalty-discount maths in the AgentCore Code Interpreter
  - Live web browsing through the AgentCore Browser tool

Run locally (after filling in config values):
  uv run main.py '{"prompt": "Hello", "customer_id": "CUST-123", "session_id": "s1"}'

Deploy to AgentCore:
  agentcore deploy

Invoke deployed agent:
  agentcore invoke '{"prompt": "Hello", "customer_id": "CUST-123", "session_id": "s1"}'
"""

# ── Imports ───────────────────────────────────────────────────────────────────
# These imports are provided. Do not remove them.
from strands import Agent, tool
from bedrock_agentcore.runtime import BedrockAgentCoreApp
from bedrock_agentcore.memory import MemoryClient
from strands.models import BedrockModel
from strands.tools.mcp.mcp_client import MCPClient
from mcp.client.streamable_http import streamable_http_client
import argparse, json
import os, asyncio, boto3
from strands.hooks import (
    HookProvider, AfterInvocationEvent, HookRegistry, MessageAddedEvent,
)
import logging
import uuid
from typing import Dict
from bedrock_agentcore.tools.code_interpreter_client import code_session
from strands_tools.browser import AgentCoreBrowser


logging.basicConfig(level=logging.WARNING)
logger = logging.getLogger("CSAI_Agent")

# ── TODO 1 — App Initialisation ───────────────────────────────────────────────
# One BedrockAgentCoreApp per deployment. It wraps this file in the web server
# that AgentCore Runtime calls for every request.
app = BedrockAgentCoreApp()


# Suppress interactive tool-consent prompts (required in headless deployments).
os.environ["BYPASS_TOOL_CONSENT"] = "true"

# The AgentCore runtime image lacks libatomic.so.1, which Playwright's Node.js
# driver needs for the browser tool. The library is shipped in ./lib and the
# dynamic loader is pointed at it; the Node driver process inherits this setting.
_LIB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib")
os.environ["LD_LIBRARY_PATH"] = _LIB_DIR + os.pathsep + os.environ.get("LD_LIBRARY_PATH", "")


# ── TODO 2 — Configuration ────────────────────────────────────────────────────
# Fill these in with fill_config.py, or by hand. They must stay plain string
# literals: setup_permissions.py reads them from this file as text.
GATEWAY_URL = "https://customersupportgateway-tzcjwdi8wm.gateway.bedrock-agentcore.us-east-1.amazonaws.com/mcp"
KB_ID       = "NDL0LWBCRA"
REGION      = "us-east-1"
MEMORY_ID   = "CustomerSupportMemory-DRq4lN8PT1"


# ── TODO 3 — Model and Clients ────────────────────────────────────────────────
model_id = "global.amazon.nova-2-lite-v1:0"

# The language model the agent reasons with.
model = BedrockModel(model_id=model_id, region_name=REGION)

# Reads and writes long-term memories in AgentCore Memory.
memory_client = MemoryClient(region_name=REGION)

# Calls the Knowledge Base Retrieve API.
_bedrock_runtime = boto3.client("bedrock-agent-runtime", region_name=REGION)


SYSTEM_PROMPT = """You are a friendly, efficient customer support agent for an online store.

Use your tools instead of guessing:
- Order status, tracking, or a customer's orders or profile: use the order tracking tools.
- Refunds, refund status, or return labels: use the refund tools. Include the refund ID,
  its status and the refund timeline in your reply.
- Products, return policies, warranties, refund timelines, or the loyalty program:
  call search_knowledge_base and answer only from what it returns.
- Loyalty discounts or any price arithmetic: call calculate_loyalty_discount. Never do
  the maths yourself and never recompute, round or reword any amount it returns. The tool
  returns a field "breakdown_text": include those lines in your reply exactly as written
  (you may add one short sentence before or after them).
- Questions about a live web page: use the browser tool. First call it with action type
  init_session and a session_name of 10-36 characters using only lowercase letters, numbers
  and hyphens (for example "web-lookup-session"). Then navigate to the URL with that same
  session_name, read what you need (for example the page title), and close the session.

The user message may begin with a "Customer Context" section. It contains facts and
preferences remembered from earlier conversations with this customer. Use it to
personalise your answer (for example their name or preferred style), and follow any
stated communication preference, such as being concise.

If a tool fails or returns nothing useful, say so honestly and suggest a next step.
Never invent order details, refund IDs, prices or policies."""


# ── TODO 4 — Namespace Helper ─────────────────────────────────────────────────
def get_namespaces(mem_client: MemoryClient, memory_id: str) -> Dict:
    """Return a dict mapping strategy type → namespace template string.

    Example: {"SEMANTIC": "cs_agent/{actorId}/facts",
              "USER_PREFERENCE": "cs_agent/{actorId}/preferences"}
    """
    namespaces = {}
    for strategy in mem_client.get_memory_strategies(memory_id):
        strategy_type = strategy.get("type") or strategy.get("memoryStrategyType")
        # Newer responses use namespaceTemplates; older ones use namespaces.
        templates = strategy.get("namespaceTemplates") or strategy.get("namespaces") or []
        if strategy_type and templates:
            namespaces[strategy_type] = templates[0]
    return namespaces


# ── TODO 5 — Memory Hook ──────────────────────────────────────────────────────
def _plain_text(message: dict) -> str:
    """Return the text of a message, or "" if it is a tool call or tool result."""
    content = message.get("content") or []
    if any("toolResult" in block or "toolUse" in block for block in content):
        return ""
    return "".join(block.get("text", "") for block in content).strip()


class MemoryHook(HookProvider):
    """Long-term memory hook for the customer support agent."""

    def __init__(
        self,
        actor_id: str,
        session_id: str,
        memory_client: MemoryClient,
        memory_id: str,
    ):
        self.actor_id = actor_id
        self.session_id = session_id
        self.memory_client = memory_client
        self.memory_id = memory_id
        try:
            self.namespaces = get_namespaces(memory_client, memory_id)
        except Exception as e:
            logger.warning("Could not load memory namespaces: %s", e)
            self.namespaces = {}

    def retrieve_customer_context(self, event: MessageAddedEvent):
        """Retrieve relevant memories and prepend them to the user message."""
        messages = event.agent.messages
        if not messages or messages[-1].get("role") != "user":
            return
        last = messages[-1]
        query = _plain_text(last)
        # Skip tool results, and messages we have already enriched.
        if not query or query.startswith("Customer Context:"):
            return

        context_lines = []
        for strategy_type, template in self.namespaces.items():
            namespace = template.replace("{actorId}", self.actor_id).replace(
                "{sessionId}", self.session_id
            )
            try:
                memories = self.memory_client.retrieve_memories(
                    memory_id=self.memory_id,
                    namespace=namespace,
                    query=query,
                    top_k=5,
                )
            except Exception as e:
                logger.warning("Memory retrieval failed for %s: %s", strategy_type, e)
                continue
            for memory in memories or []:
                text = (memory.get("content") or {}).get("text", "").strip()
                if text:
                    context_lines.append(f"[{strategy_type}] {text}")

        if context_lines:
            context = "\n".join(context_lines)
            last["content"] = [{"text": f"Customer Context:\n{context}\n\n{query}"}]

    def save_support_interaction(self, event: AfterInvocationEvent):
        """Save the completed turn to memory after the agent responds."""
        messages = event.agent.messages
        customer_query = agent_response = None

        for message in reversed(messages):
            text = _plain_text(message)
            if not text:
                continue
            if message.get("role") == "assistant" and agent_response is None:
                agent_response = text
            elif message.get("role") == "user" and agent_response is not None:
                # Store what the customer actually said, without the injected context.
                if text.startswith("Customer Context:"):
                    text = text.split("\n\n", 1)[-1]
                customer_query = text
                break

        if not (customer_query and agent_response):
            return
        try:
            self.memory_client.create_event(
                memory_id=self.memory_id,
                actor_id=self.actor_id,
                session_id=self.session_id,
                messages=[(customer_query, "USER"), (agent_response, "ASSISTANT")],
            )
        except Exception as e:
            logger.warning("Saving the interaction to memory failed: %s", e)

    def register_hooks(self, registry: HookRegistry) -> None:  # type: ignore
        """Register both memory callbacks."""
        registry.add_callback(MessageAddedEvent, self.retrieve_customer_context)
        registry.add_callback(AfterInvocationEvent, self.save_support_interaction)


# ── TODO 6 — Knowledge Base Tool ─────────────────────────────────────────────
@tool
def search_knowledge_base(query: str) -> str:
    """
    Search the product catalog and support knowledge base.
    Use this for product specifications, return policies, warranty
    information, refund timelines, loyalty program details (tiers, benefits,
    earning and redeeming points), and order status definitions.

    Args:
        query: The question or topic to search for

    Returns:
        Relevant information retrieved from the knowledge base
    """
    if not KB_ID or KB_ID.startswith("<"):
        return "Knowledge base not configured. Set KB_ID in main.py."

    try:
        resp = _bedrock_runtime.retrieve(
            knowledgeBaseId=KB_ID,
            retrievalQuery={"text": query},
        )
    except Exception as e:
        logger.warning("Knowledge base search failed: %s", e)
        return f"Knowledge base search failed: {e}"

    results = resp.get("retrievalResults", [])
    if not results:
        return "No relevant information was found in the knowledge base."

    chunks = [r.get("content", {}).get("text", "").strip() for r in results]
    return "\n---\n".join(chunk for chunk in chunks if chunk)


# ── TODO 7 — Loyalty Discount Tool (Code Interpreter) ────────────────────────
TIER_RATES = {"silver": 0.00, "gold": 0.10, "platinum": 0.15}

# Breakdowns produced by calculate_loyalty_discount during the current request.
# invoke() uses them to check the final answer quotes the calculator's numbers.
_LAST_BREAKDOWNS: list = []


def _money(value: float) -> str:
    return f"${float(value):,.2f}"


def _format_breakdown(r: dict) -> str:
    """Turn the calculator result into fixed, customer-ready lines (no model arithmetic)."""
    pct = r["tier_discount_pct"]
    pct_text = f"{pct:g}%"
    subtotal = r.get("subtotal_after_points", r["order_total"])
    lines = [
        f"Order total: {_money(r['order_total'])}",
        f"Points redeemed: {r['points_redeemed']:,} points = {_money(r.get('points_value', 0))} off",
        f"Subtotal after points: {_money(subtotal)}",
        f"{r['tier']} tier discount: {pct_text} of {_money(subtotal)} = {_money(r['tier_discount'])}",
        f"Final total: {_money(r['final_total'])}",
        f"Total savings: {_money(r.get('total_savings', r['order_total'] - r['final_total']))}",
        f"Points remaining (unredeemed): {r['remaining_points']:,}",
    ]
    if "points_earned" in r:
        lines.append(f"Points earned on this order: {r['points_earned']:,} "
                     f"(balance after earning: {r['new_points_balance']:,})")
    return "\n".join(lines)


def _required_values(r: dict) -> list:
    """The figures a correct customer answer must contain."""
    return [
        _money(r.get("points_value", 0)),
        _money(r["tier_discount"]),
        _money(r["final_total"]),
        _money(r.get("total_savings", r["order_total"] - r["final_total"])),
        f"{r['remaining_points']:,}",
    ]


def _calculator_output(event: dict) -> dict:
    """Extract the JSON the sandbox program printed from a Code Interpreter event."""
    result = event.get("result", event)
    for item in result.get("content", []):
        text = item.get("text") if isinstance(item, dict) else None
        if text and text.strip().startswith("{"):
            return json.loads(text)
    structured = result.get("structuredContent", {})
    stdout = structured.get("stdout") if isinstance(structured, dict) else None
    if stdout:
        return json.loads(stdout)
    raise RuntimeError(f"No calculator JSON in Code Interpreter result: {result}")


@tool
def calculate_loyalty_discount(
    loyalty_points: int,
    tier: str,
    order_total: float,
    product_category: str = "standard",
) -> str:
    """
    Calculate the loyalty discount for a customer order using the
    AgentCore Code Interpreter. Runs exact arithmetic in a secure sandbox.

    Args:
        loyalty_points:   Customer's current points balance
        tier:             Customer tier — Silver, Gold, or Platinum
        order_total:      Order total in USD
        product_category: standard, device, or fresh

    Returns:
        JSON with the calculator result (points_redeemed, tier_discount_pct,
        final_total, remaining_points, ...) and "breakdown_text", the exact
        lines to show the customer
    """
    # Self-contained program: every business rule lives inside the string, so
    # the sandbox needs nothing from this file. repr() makes the inputs safe
    # Python literals.
    code = f"""
import json, math

loyalty_points = int({int(loyalty_points)!r})
tier = {str(tier).strip().capitalize()!r}
order_total = float({float(order_total)!r})
product_category = {str(product_category).strip().lower()!r}

earn_rates = {{"standard": 1, "device": 2, "fresh": 5}}
tier_rates = {{"Silver": 0.00, "Gold": 0.10, "Platinum": 0.15}}

# Points: 100 points = $1, redeem in blocks of 500,
# and never more than 50% of the order total.
max_points_by_order = int(order_total * 0.5 * 100)
redeemable = min(loyalty_points, max_points_by_order)
points_redeemed = (redeemable // 500) * 500
points_value = points_redeemed / 100

# The tier discount applies to the subtotal AFTER points are redeemed.
subtotal = round(order_total - points_value, 2)
tier_discount_pct = tier_rates.get(tier, 0.0) * 100
tier_discount = round(subtotal * tier_rates.get(tier, 0.0), 2)
final_total = round(subtotal - tier_discount, 2)

total_savings = round(order_total - final_total, 2)
points_earned = math.floor(final_total * earn_rates.get(product_category, 1))
remaining_points = loyalty_points - points_redeemed

print(json.dumps({{
    "tier": tier,
    "order_total": order_total,
    "points_redeemed": points_redeemed,
    "points_value": points_value,
    "subtotal_after_points": subtotal,
    "tier_discount_pct": tier_discount_pct,
    "tier_discount": tier_discount,
    "final_total": final_total,
    "total_savings": total_savings,
    "points_earned": points_earned,
    "remaining_points": remaining_points,
    "new_points_balance": remaining_points + points_earned,
}}))
"""

    try:
        with code_session(REGION) as client:
            response = client.invoke(
                "executeCode",
                {"code": code, "language": "python", "clearContext": True},
            )
            result = None
            for event in response["stream"]:
                result = _calculator_output(event)
                break
        if result is None:
            raise RuntimeError("Code Interpreter returned no result")
        result["source"] = "AgentCore Code Interpreter"

    except Exception as e:
        # Fallback: tier discount only, no points redemption.
        logger.warning("Code Interpreter unavailable, using fallback: %s", e)
        rate = TIER_RATES.get(str(tier).strip().lower(), 0.0)
        tier_discount = round(order_total * rate, 2)
        final_total = round(order_total - tier_discount, 2)
        result = {
            "note": "Code Interpreter unavailable; tier discount only, no points redeemed.",
            "source": "fallback",
            "tier": str(tier).strip().capitalize(),
            "order_total": order_total,
            "points_redeemed": 0,
            "points_value": 0.0,
            "subtotal_after_points": order_total,
            "tier_discount_pct": rate * 100,
            "tier_discount": tier_discount,
            "final_total": final_total,
            "total_savings": round(order_total - final_total, 2),
            "remaining_points": loyalty_points,
        }

    result["breakdown_text"] = _format_breakdown(result)
    logger.warning("Calculator result: %s", json.dumps(result))
    _LAST_BREAKDOWNS.append(result)
    return json.dumps(result)


def _validate_discount_answer(answer: str) -> str:
    """
    Output validation: if the agent ran the calculator but its answer does not
    contain every calculated figure, replace the answer with the calculator's
    exact breakdown, so the customer never sees a figure that disagrees with
    the tool (for example a tier discount recomputed on the wrong subtotal).
    """
    if not _LAST_BREAKDOWNS:
        return answer
    result = _LAST_BREAKDOWNS[-1]
    missing = [v for v in _required_values(result) if v not in answer]
    if not missing:
        return answer
    logger.warning("Answer missing calculator values %s; replacing with exact breakdown", missing)
    return ("Here is your exact loyalty discount breakdown, calculated in our secure "
            f"calculator:\n{result['breakdown_text']}")


# ── TODO 8 — Agent Entrypoint ─────────────────────────────────────────────────
@app.entrypoint
async def invoke(payload, context=None):
    """
    Main handler called by AgentCore for every incoming request.

    Expected payload keys:
      prompt      (str, required) — the customer's message
      customer_id (str, optional) — unique customer identifier
      session_id  (str, optional) — session identifier; generated if absent
    """
    user_input = (payload or {}).get("prompt", "").strip()
    if not user_input:
        return "Please include a 'prompt' in the request."
    actor_id = payload.get("customer_id") or "anonymous"
    session_id = payload.get("session_id") or str(uuid.uuid4())

    _LAST_BREAKDOWNS.clear()
    try:
        memory_hook = MemoryHook(actor_id, session_id, memory_client, MEMORY_ID)
        agent_core_browser = AgentCoreBrowser(region=REGION)

        tools = [search_knowledge_base, calculate_loyalty_discount, agent_core_browser.browser]

        # Connect to the AgentCore Gateway over MCP (NONE authorizer, no signing).
        mcp_client = MCPClient(lambda: streamable_http_client(GATEWAY_URL))
        with mcp_client:
            gateway_tools = mcp_client.list_tools_sync()
            tools.extend(gateway_tools)

            agent = Agent(
                model=model,
                tools=tools,
                hooks=[memory_hook],
                system_prompt=SYSTEM_PROMPT,
            )
            response = await agent.invoke_async(user_input)

        answer = next((block["text"] for block in response.message.get("content", [])
                       if "text" in block), str(response))
        return _validate_discount_answer(answer)

    except Exception as e:
        logger.exception("Agent invocation failed")
        return f"Sorry, something went wrong while handling your request: {e}"


# ── CLI entry point (do not modify) ──────────────────────────────────────────
def main():
    """Run one invocation from the command line for local testing."""
    parser = argparse.ArgumentParser()
    parser.add_argument("payload", type=str)
    args = parser.parse_args()
    response = asyncio.run(invoke(json.loads(args.payload)))
    print(response)


if __name__ == "__main__":
    app.run()
    # Uncomment the line below and comment app.run() for local CLI testing:
    # main()
