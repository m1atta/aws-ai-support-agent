"""Look up the project's AWS resources and write their IDs into main.py.

Finds, in us-east-1:
  - the AgentCore Gateway named CustomerSupportGateway   -> GATEWAY_URL
  - the Knowledge Base named CustomerSupportKB            -> KB_ID
  - the AgentCore Memory whose ID starts CustomerSupportMemory -> MEMORY_ID

Usage (from the starter folder):  uv run fill_config.py
"""
import re
import sys
from pathlib import Path

import boto3

REGION = "us-east-1"
GATEWAY_NAME = "CustomerSupportGateway"
KB_NAME = "CustomerSupportKB"
MEMORY_PREFIX = "CustomerSupportMemory"

control = boto3.client("bedrock-agentcore-control", region_name=REGION)
bedrock_agent = boto3.client("bedrock-agent", region_name=REGION)
found, problems = {}, []

# Gateway
gateways = control.list_gateways(maxResults=100).get("items", [])
match = [g for g in gateways if g.get("name") == GATEWAY_NAME]
if match:
    found["GATEWAY_URL"] = control.get_gateway(gatewayIdentifier=match[0]["gatewayId"])["gatewayUrl"]
else:
    problems.append(f"No gateway named {GATEWAY_NAME}. Found: {[g.get('name') for g in gateways]}")

# Knowledge Base
kbs = bedrock_agent.list_knowledge_bases(maxResults=100).get("knowledgeBaseSummaries", [])
match = [k for k in kbs if k.get("name") == KB_NAME]
if match:
    found["KB_ID"] = match[0]["knowledgeBaseId"]
    if match[0].get("status") != "ACTIVE":
        problems.append(f"Knowledge base status is {match[0].get('status')}, not ACTIVE yet.")
else:
    problems.append(f"No knowledge base named {KB_NAME}. Found: {[k.get('name') for k in kbs]}")

# Memory
memories = control.list_memories(maxResults=100).get("memories", [])
match = [m for m in memories if m.get("id", "").startswith(MEMORY_PREFIX)]
if match:
    found["MEMORY_ID"] = match[0]["id"]
    if match[0].get("status") != "ACTIVE":
        problems.append(f"Memory status is {match[0].get('status')}, not ACTIVE yet.")
else:
    problems.append(f"No memory starting with {MEMORY_PREFIX}. Found: {[m.get('id') for m in memories]}")

found["REGION"] = REGION

# Write into main.py
main_py = Path(__file__).resolve().parent / "main.py"
source = main_py.read_text(encoding="utf-8")
for name, value in found.items():
    source, count = re.subn(
        rf'^({name}\s*=\s*)"[^"]*"', lambda m: f'{m.group(1)}"{value}"', source, count=1, flags=re.M
    )
    print(f"{name:12} = {value}" + ("" if count else "   (line not found in main.py!)"))
main_py.write_text(source, encoding="utf-8")

for p in problems:
    print("WARNING:", p)
print("main.py updated." if not problems else "main.py partly updated; fix the warnings and rerun.")
sys.exit(1 if problems else 0)
