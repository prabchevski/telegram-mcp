"""Canonical advertised tool names for every supported local client/platform."""
REACTION_TOOLS = ("telegram_react_to_message", "telegram_get_reaction_status")

NAVIGATION_AND_CHANGE_TOOLS = (
    "telegram_resolve_message_link",
    "telegram_get_message_link",
    "telegram_list_chat_folders",
    "telegram_list_forum_topics",
    "telegram_list_chat_members",
    "telegram_get_chat_changes",
    "telegram_get_scheduled_message_change_status",
)
SCHEDULE_CHANGE_TOOLS = (
    "telegram_prepare_scheduled_message_change",
    "telegram_apply_scheduled_message_change",
)

INSIGHT_TOOLS = (
    "telegram_get_message_engagement",
    "telegram_list_saved_topics",
    "telegram_get_saved_topic_history",
    "telegram_get_chat_event_log",
    "telegram_get_chat_message_counts",
    "telegram_get_newsfeed",
    "telegram_get_speech_recognition_languages",
    "telegram_transcribe_file",
    "telegram_get_checklist",
    "telegram_get_checklist_edit_status",
)
CHECKLIST_WRITE_TOOLS = (
    "telegram_prepare_checklist",
    "telegram_prepare_checklist_edit",
    "telegram_apply_checklist_edit",
)

DEFAULT_TOOLS = (
    "telegram_search_messages",
    "telegram_get_message",
    "telegram_get_context",
    "telegram_get_media",
    "telegram_list_voice_messages",
    "telegram_transcribe_voice",
    "telegram_list_chats",
    "telegram_get_chat_history",
    "telegram_search_chat_messages",
    "telegram_download_file",
    "telegram_get_message_thread",
    "telegram_get_chat_draft",
    "telegram_get_scheduled_messages",
    "telegram_search_public_posts",
    "telegram_get_public_search_quota",
    "telegram_get_me",
    "telegram_get_pin_info",
    "telegram_get_pin_status",
    "telegram_get_group_upgrade_status",
    *REACTION_TOOLS,
    "telegram_get_poll",
    *NAVIGATION_AND_CHANGE_TOOLS,
    *INSIGHT_TOOLS,
)

GROUP_UPGRADE_TOOLS = (
    "telegram_prepare_group_upgrade",
    "telegram_upgrade_group",
)

PIN_TOOLS = (
    "telegram_pin_message",
    "telegram_unpin_message",
)

EDIT_TOOLS = (
    "telegram_prepare_message_edit",
    "telegram_edit_message",
    "telegram_get_edit_status",
)
RELAY_TOOLS = (
    "telegram_prepare_forward",
    "telegram_get_inline_bot_results",
    "telegram_prepare_inline_message",
)
POLL_WRITE_TOOLS = (
    "telegram_prepare_poll",
    "telegram_prepare_poll_edit",
    "telegram_apply_poll_edit",
    "telegram_get_poll_edit_status",
)
OUTGOING_TOOLS = (
    "telegram_prepare_message",
    *RELAY_TOOLS,
    "telegram_send_message",
    "telegram_get_send_status",
    "telegram_set_chat_draft",
    *EDIT_TOOLS,
    *SCHEDULE_CHANGE_TOOLS,
    *POLL_WRITE_TOOLS,
    *CHECKLIST_WRITE_TOOLS,
)


def advertised_tools(*, sending: bool = False, pinning: bool = False,
                     group_upgrades: bool = False) -> tuple[str, ...]:
    return (DEFAULT_TOOLS + (OUTGOING_TOOLS if sending else ())
            + (PIN_TOOLS if pinning else ())
            + (GROUP_UPGRADE_TOOLS if group_upgrades else ()))
