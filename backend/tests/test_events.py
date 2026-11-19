from agent.events import project


def test_thinking_delta_is_not_projected():
    assert project(
        {
            "type": "message_update",
            "assistantMessageEvent": {"type": "thinking_delta", "delta": "private reasoning"},
        }
    ) is None


def test_text_delta_is_still_projected():
    assert project(
        {
            "type": "message_update",
            "assistantMessageEvent": {"type": "text_delta", "delta": "visible answer", "contentIndex": 0},
        }
    ) == ("pi.message_update", {"type": "text_delta", "delta": "visible answer", "contentIndex": 0})
