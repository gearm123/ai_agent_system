"""Where a conversation's messages are delivered."""

from app.channels.deliver import send_to_conversation

__all__ = ["send_to_conversation"]
