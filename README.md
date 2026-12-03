# AI Customer Support Agent on Amazon Bedrock AgentCore

A customer support agent for a fictional e-commerce store, built with the **Strands Agents SDK** and deployed to **Amazon Bedrock AgentCore Runtime**. One conversational agent tracks orders, processes refunds, answers product and policy questions, remembers customers across sessions, calculates loyalty discounts exactly, and reads live web pages.

## What it can do

| Capability | How it works | AgentCore service |
|---|---|---|
| Order tracking | Calls a Lambda through an API Gateway REST API (`get_order`, `get_customer_orders`, `get_customer`) | Gateway (MCP) |
| Refunds and return labels | Calls a Lambda directly (`initiate_refund`, `check_refund_status`, `get_return_label`) | Gateway (MCP) |
| Product and policy answers | `search_knowledge_base` tool calls the Retrieve API on a managed Knowledge Base built from `product_catalog.txt` | Knowledge Base (RAG) |
| Cross-session memory | A `MemoryHook` adds remembered facts and preferences to each message and saves every turn | Memory |
| Loyalty discount maths | `calculate_loyalty_discount` runs a self-contained Python program in a sandbox, with a tier-only fallback | Code Interpreter |
| Live web browsing | `AgentCoreBrowser` drives a remote browser | Browser |

## Architecture

```
Customer ── agentcore invoke ──> AgentCore Runtime (main.py, Strands agent, Nova 2 Lite)
                                    │
                                    ├── MCP ──> AgentCore Gateway (CustomerSupportGateway)
                                    │             ├── order-tracker target ──> API Gateway ──> Lambda order-tracker
                                    │             └── refund-processor target ──> Lambda refund-processor
                                    ├── Retrieve API ──> Knowledge Base (CustomerSupportKB) ──> S3 product_catalog.txt
                                    ├── MemoryHook ──> AgentCore Memory (facts + preferences strategies)
                                    ├── Code Interpreter sandbox (loyalty discount)
                                    └── AgentCore Browser (live web pages)
```

## Repository contents

| Path | Purpose |
|---|---|
| `main.py` | The agent: app entrypoint, tools, memory hook, system prompt |
| `lambda/` | Lambda code for order tracking and refunds, plus the refund tool schema |
| `lib/libatomic.so.1` | ARM64 library the browser tool needs at runtime (see "Challenges and fixes") |
| `fill_config.py` | Looks up the Gateway URL, Knowledge Base ID and Memory ID and writes them into `main.py` |
| `run_tests.sh` | Runs the six test scenarios and saves each output to `test_outputs/` (Test 5 also saves the raw calculator result from the runtime logs) |
| `setup_permissions.py` | Grants the deployed agent access to the Knowledge Base, Memory and Browser |
| `test_outputs/` | Text output of every test run |
| `screenshots/` | Evidence screenshots |
| `REFLECTION.md` | Written reflection |

## Test results

All six required scenarios pass.

### Test 1: Order tracking (Gateway, API Gateway target)
Returns status SHIPPED, carrier UPS, tracking number TRK987654321 and the estimated delivery date.

![Test 1](screenshots/test1_order_tracking_b.png)

### Test 2: Refund processing (Gateway, Lambda target)
Returns refund ID REF-0011V4H4, status APPROVED and the 3–5 business day timeline.

![Test 2](screenshots/test2_refund_processing.png)

### Test 3: Knowledge Base (RAG)
Platinum tier benefits retrieved from the catalog: free same-day shipping, 15% discount, priority support.

![Test 3](screenshots/test3_knowledge_base_rag.png)

### Test 4: Long-term memory across sessions
Session A: the customer introduces herself as Jane and asks for concise answers.

![Test 4 session A](screenshots/test4a_session_A.png)

The records the Memory strategies extracted:

![Memory records](screenshots/test4_memory_records.png)

A new session with the same customer ID recalls both:

![Test 4 session B](screenshots/test4b_session_B_recall.png)

### Test 5: Loyalty discount (Code Interpreter)
Gold member, 4,250 points, $150 standard order: 4,000 points = $40.00 off, 10% Gold discount on the $110.00 subtotal = $11.00, final total $99.00, total savings $51.00, 250 points unredeemed (349 after earning 99 new points). The screenshot shows the agent's answer and, below it, the raw Code Interpreter result from the runtime logs; every figure matches.

![Test 5](screenshots/test5_loyalty_discount.png)

### Test 6: Browser tool
Reads the live title of udacity.com: "Learn the Latest Tech Skills; Advance Your Career | Udacity".

![Test 6](screenshots/test6_browser.png)

## Challenges and fixes

**Memory needed more time.** The first Session B ran 60 seconds after Session A and did not recall the name. Listing the memory records a few minutes later showed both facts had been stored, because extraction runs in the background. A new session after that recalled them correctly.

![First attempt](screenshots/test4_first_try_session_B_too_early.png)

**The browser tool would not start.** First the model invented a session name that broke the tool's naming rule, fixed by stating the rule in the system prompt. Then the runtime logs showed the real problem: Playwright's Node.js driver could not load `libatomic.so.1`, which the AgentCore runtime image lacks.

![Session name error](screenshots/test6_first_try_session_name_error.png)
![Runtime log](screenshots/test6_runtime_log_libatomic_error.png)

The fix ships the ARM64 library in `lib/` and points `LD_LIBRARY_PATH` at it in `main.py`. The test only passed after stopping the old runtime session, which was still running the pre-fix code.

**The model misreported a calculated figure.** In the first submission the calculator returned the correct $11 Gold discount, but the model's summary said "$15" (10% of $150 instead of $110). The tool now returns a ready-made `breakdown_text` that the agent must copy exactly, and `invoke()` checks the final answer: if any calculated figure is missing, the reply is replaced with the calculator's breakdown.

**Version pin.** `strands-agents-tools` 0.9.0 removed the browser tool, so `pyproject.toml` pins it below 0.9.0.

See [REFLECTION.md](REFLECTION.md) for the full write-up.

## How to run

All resources live in `us-east-1`. After creating the Lambdas, REST API, Gateway, Memory and Knowledge Base:

```bash
uv sync --python 3.13
uv run fill_config.py
uv run agentcore configure --entrypoint main.py --name customer_support_agent \
  --deployment-type direct_code_deploy --runtime PYTHON_3_13 --disable-memory
uv run agentcore deploy
uv run setup_permissions.py
bash run_tests.sh          # all six tests, or: bash run_tests.sh 3
```

Clean up with `uv run agentcore destroy`, then delete the Gateway, Memory, Knowledge Base, S3 bucket, REST API and Lambda functions.

## Acknowledgements

Built as the final project of Udacity's *Building Agents with Amazon Bedrock AgentCore and Strands SDK* course, from Udacity's starter code. I used an AI assistant (Claude) for help with the implementation and debugging.
