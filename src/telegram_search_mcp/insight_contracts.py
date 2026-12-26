"""Allowlisted request and response models, loaded only after dependency setup."""
from . import checklists as lists
from . import file_speech as speech
from . import insights as data
from .paths import profile_root
from . import sending_settings

OPERATIONS = {
    "get_message_engagement": (data.Engagement, data.EngagementResult),
    "list_saved_topics": (data.Page, data.TopicPage),
    "get_saved_topic_history": (data.SavedHistory, data.Messages),
    "get_chat_event_log": (data.Events, data.EventPage),
    "get_chat_message_counts": (data.Counts, data.CountsResult),
    "get_newsfeed": (data.Feed, data.Messages),
    "get_speech_recognition_languages": (speech.Languages, speech.LanguageResult),
    "transcribe_file": (speech.Audio, speech.Transcript),
    "get_checklist": (data.Exact, lists.Checklist),
    "get_checklist_edit_status": (lists.EditId, lists.EditResult),
    "prepare_checklist": (lists.Prepare, lists.Prepared),
    "prepare_checklist_edit": (lists.Change, lists.EditResult),
    "apply_checklist_edit": (lists.EditId, lists.EditResult),
}


def dispatch(backend, session, operation, req):
    if operation == "get_message_engagement":
        return data.engagement(session, req)
    if operation == "list_saved_topics":
        return session.saved_topics.page(session, req)
    if operation == "get_saved_topic_history":
        return data.saved_history(session, req)
    if operation == "get_chat_event_log":
        return data.events(session, req)
    if operation == "get_chat_message_counts":
        return data.counts(session, req)
    if operation == "get_newsfeed":
        return data.newsfeed(session, req)
    if operation == "get_speech_recognition_languages":
        return speech.languages(session, req)
    if operation == "transcribe_file":
        return speech.transcribe_file(session, req, profile_root(backend.profile) / "audio-uploads")
    if operation == "get_checklist":
        return lists.read(session, req)
    if operation == "prepare_checklist":
        return lists.prepare(backend, session, req)
    if operation in {"get_checklist_edit_status", "prepare_checklist_edit", "apply_checklist_edit"}:
        return lists.edit(session, operation, req, profile_root(backend.profile) / "checklist-edits", sending_settings.sending_enabled)
    raise ValueError("Invalid operation")
