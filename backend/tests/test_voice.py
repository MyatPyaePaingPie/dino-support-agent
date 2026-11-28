"""Voice session config: same tools and rules as chat, in the Realtime shape."""

from app import agent, sessions, tools, voice


def _session(**kw) -> sessions.Session:
    base = dict(id="00000000-0000-0000-0000-000000000001", turn=3, verified_customer_id=None,
                failed_verifications=0, pending_action=None)
    return sessions.Session(**{**base, **kw})


def test_realtime_tools_match_chat_tools_flat():
    rt = voice.realtime_tools()
    assert [t["name"] for t in rt] == list(tools.TOOLS)
    for t in rt:
        assert t["type"] == "function" and "function" not in t and "strict" not in t
        assert t["parameters"]["type"] == "object"


def test_instructions_carry_prompt_state_and_history():
    s = _session(verified_customer_id="C-1001",
                 pending_action={"summary": "Late-delivery credit for DD-50001", "amount_usd": 40.0})
    text = voice.instructions(s, [{"role": "user", "content": "my egg was late"},
                                  {"role": "assistant", "content": "Let me check."}])
    assert agent.SYSTEM_PROMPT in text and voice.VOICE_RULES in text
    assert "Channel: voice" in text and "C-1001" in text
    assert "awaiting the customer's yes" in text
    assert "Customer: my egg was late" in text and "You: Let me check." in text


def test_state_block_lists_done_actions_with_reference():
    done = [{"kind": "issue_late_credit", "shipment_id": "DD-50001", "amount_usd": 180, "reference": "CR-ABC123"}]
    text = agent._state_block(_session(verified_customer_id="C-1001"), "chat", done)
    assert "issue late credit for DD-50001 $180.00, reference CR-ABC123" in text


def test_session_config_interrupts_and_transcribes():
    cfg = voice.session_config(_session(), [])
    vad = cfg["audio"]["input"]["turn_detection"]
    assert vad["type"] == "server_vad" and vad["interrupt_response"] and vad["create_response"]
    assert cfg["audio"]["input"]["transcription"]["model"]
    assert "Conversation so far" not in cfg["instructions"]
