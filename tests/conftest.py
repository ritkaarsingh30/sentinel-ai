"""Shared test setup. Nothing here talks to AWS or Groq.

- Env vars are set BEFORE any project import, because config.py reads them at import time.
- `fake_llm` swaps the Groq client for FakeLLM, which answers from canned text
  based on which agent is asking (it looks at the system prompt).
"""

import json
import os
import sys

os.environ.update({
    "GROQ_API_KEY": "test-key",          # ChatGroq needs a value to build; never used
    "USE_MOCK_DATA": "true",
    "AWS_ACCESS_KEY_ID": "testing",       # fake creds so boto3 never touches a real account
    "AWS_SECRET_ACCESS_KEY": "testing",
    "AWS_REGION": "us-east-1",
    "AWS_DEFAULT_REGION": "us-east-1",
})
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
from langchain_core.messages import AIMessage


class FakeLLM:
    """Stands in for ChatGroq. Records every call so tests can inspect the prompts."""

    def __init__(self, supervisor_choice="metrics_agent"):
        self.supervisor_choice = supervisor_choice
        self.calls = []  # list of (system_prompt, user_prompt)

    def invoke(self, messages):
        system, user = messages[0].content, messages[1].content
        self.calls.append((system, user))
        if "deciding whether to run the metrics_agent" in system:
            return AIMessage(content=self.supervisor_choice)
        if "log analysis" in system:
            return AIMessage(content="- DB connection pool exhausted, 500s on /orders")
        if "metrics analysis" in system:
            return AIMessage(content="- error rate 0.5% -> 80% at 02:13")
        if "Root Cause Analysis" in system:
            return AIMessage(content="**Root Cause:** RDS connection pool exhausted")
        if "remediating" in system:
            return AIMessage(content="1. [IMMEDIATE] [~5min] Raise max_connections\n"
                                     "2. [FOLLOW-UP] [~1h] Add RDS Proxy")
        if "post-incident report" in system:
            return AIMessage(content=json.dumps({"title": "Pool exhausted", "severity": "P2"}))
        raise AssertionError(f"FakeLLM got a prompt it doesn't know: {system[:60]}")

    def prompts_for(self, phrase):
        """User prompts sent to the agent whose system prompt contains `phrase`."""
        return [user for system, user in self.calls if phrase in system]


@pytest.fixture
def fake_llm(monkeypatch):
    import agents.graph as graph_module
    llm = FakeLLM()
    monkeypatch.setattr(graph_module, "_llm", llm)
    return llm
