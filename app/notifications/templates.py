"""Short texts for notifications. Missing fields render as empty."""

from __future__ import annotations


TEMPLATES = {
    "approval_requested": "Approval needed: {summary}",
    "approval_finished": "{summary} Status: {status}.",
    "approval_rejected": "Rejected: {summary} {reason}",
    "reminder_due": "Reminder: {text}",
    "agent_reply": "{text}",
    "plain": "{text}",
    "escalation": "A customer needs a person. {reason} {summary}\n{contact}",
    "lead_captured": "New lead. {contact}\nInterest: {interest}\n{summary}\nConversation: {link}",
    "handoff_message": "New message while the team has this conversation: {text}",
    "escalation_unclaimed": "Still waiting for a person ({waiting}). {reason} {summary}\n{contact}",
    "escalation_managers": "Unclaimed for 30 minutes. {reason} {summary}\n{contact}",
    "usage_notice": "{text}",
    "connection_needs_reconnect": "Reconnect {platform}. The saved sign-in was rejected.",
}


class _Blank(dict):
    def __missing__(self, key: str) -> str:
        return ""


def render_template(template: str, data: dict) -> str:
    pattern = TEMPLATES.get(template, "{text}")
    values = _Blank({key: "" if value is None else str(value) for key, value in data.items()})
    return pattern.format_map(values).strip()
