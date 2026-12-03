#!/usr/bin/env bash
# Runs the six required test scenarios against the deployed agent and saves
# each output to test_outputs/. Usage (from the starter folder):
#   bash run_tests.sh          run all six
#   bash run_tests.sh 3        run only test 3
cd "$(dirname "$0")"
mkdir -p test_outputs

run() {  # run <file-name> <title> <json-payload>
  echo "=================================================================="
  echo "$2"
  echo "Payload: $3"
  echo "=================================================================="
  { echo "### $2"; echo "\$ agentcore invoke '$3'"; echo; uv run agentcore invoke "$3"; } 2>&1 | tee "test_outputs/$1.txt"
  echo
}

want() { [ -z "$1" ] || [ "$1" = "$2" ]; }
ONLY="$1"

want "$ONLY" 1 && run test1_order_tracking "Test 1 - Order Tracking" \
  '{"prompt": "Can you track order ORD-001?", "customer_id": "CUST-123", "session_id": "t1"}'

want "$ONLY" 2 && run test2_refund "Test 2 - Refund Processing" \
  '{"prompt": "I want to return my Kindle Paperwhite (ORD-002). Please initiate a refund.", "customer_id": "CUST-123", "session_id": "t2"}'

want "$ONLY" 3 && run test3_knowledge_base "Test 3 - Knowledge Base (RAG)" \
  '{"prompt": "What are the benefits of the Platinum loyalty tier?", "customer_id": "CUST-123", "session_id": "t3"}'

if want "$ONLY" 4; then
  run test4a_memory_session_A "Test 4 - Long-Term Memory, Session A" \
    '{"prompt": "Hi, I am Jane. I prefer concise responses.", "customer_id": "CUST-123", "session_id": "s-A"}'
  echo "Waiting 60 seconds for memory extraction..."
  sleep 60
  run test4b_memory_session_B "Test 4 - Long-Term Memory, Session B" \
    '{"prompt": "Do you remember my name and communication preference?", "customer_id": "CUST-123", "session_id": "s-B"}'
fi

if want "$ONLY" 5; then
  run test5_loyalty_discount "Test 5 - Loyalty Discount Calculation" \
    '{"prompt": "I am a Gold member with 4250 points. Calculate my discount on a $150 standard order.", "customer_id": "CUST-123", "session_id": "t5"}'
  echo "Fetching the raw Code Interpreter result from the deployed agent's logs..."
  sleep 15
  LOG_GROUP=$(aws logs describe-log-groups --log-group-name-prefix /aws/bedrock-agentcore/runtimes/customer_support_agent \
    --query 'logGroups[0].logGroupName' --output text)
  { echo "### Test 5 - raw calculator output (deployed runtime log: $LOG_GROUP)"; echo;
    aws logs tail "$LOG_GROUP" --since 10m --format short | grep "Calculator result" | tail -1; } \
    2>&1 | tee test_outputs/test5_raw_calculator_output.txt
  echo
fi

want "$ONLY" 6 && run test6_browser "Test 6 - Browser Tool" \
  '{"prompt": "Go to https://www.udacity.com and tell me the page title.", "customer_id": "CUST-123", "session_id": "t6"}'

echo "Outputs saved in test_outputs/"
