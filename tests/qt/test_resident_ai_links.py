"""Web links in Resident AI replies are clickable anchors and can be saved."""

from __future__ import annotations

from orion.state.models import ComponentStatus, StatusKind
from orion.ui.pages.resident_ai import ResidentAIChatPage


class _FakeResidentViewModel:
    conversation_id = "chat-links"

    def __init__(self, messages: list[dict[str, str]]) -> None:
        self._messages = messages

    def conversations(self):
        return [{"conversation_id": self.conversation_id, "title": "Saved"}]

    def create_conversation(self):
        return self.conversation_id

    def load_conversation(self, _identifier):
        return list(self._messages)

    def model_status(self):
        return ComponentStatus("resident_ai", "CONNECTED", StatusKind.OPERATIONAL, "test model")

    def can_send(self, text):
        return bool(text.strip())

    def stream_reply(self, _text, _on_delta):
        return None

    def cancel_generation(self):
        return True

    def create_task(self, _text, _request_id):
        return type("Result", (), {"message": "accepted"})()


def _make_page(qtbot, content: str) -> ResidentAIChatPage:
    page = ResidentAIChatPage(
        _FakeResidentViewModel([{"role": "assistant", "content": content, "status": "complete"}])
    )
    qtbot.addWidget(page)
    qtbot.waitUntil(lambda: content.split()[0] in page.transcript_text(), timeout=5_000)
    return page


def test_bare_urls_become_clickable_anchors(qtbot) -> None:
    page = _make_page(qtbot, "See https://example.com/docs for details.")

    assert page.link_targets() == ["https://example.com/docs"]


def test_markdown_links_use_their_target_and_keep_the_label(qtbot) -> None:
    page = _make_page(qtbot, "Read [the docs](https://example.com/md) now.")

    assert page.link_targets() == ["https://example.com/md"]
    assert "the docs" in page.transcript_text()


def test_trailing_punctuation_is_not_part_of_the_link(qtbot) -> None:
    page = _make_page(qtbot, "Try https://example.com/a?b=1, then stop.")

    assert page.link_targets() == ["https://example.com/a?b=1"]


def test_plain_text_has_no_links(qtbot) -> None:
    page = _make_page(qtbot, "No web address here.")

    assert page.link_targets() == []


def test_links_can_be_saved_as_shortcut_markdown_and_text(qtbot, tmp_path) -> None:
    page = _make_page(qtbot, "Nothing to open.")

    shortcut = tmp_path / "saved.url"
    assert page._save_link("https://example.com", str(shortcut)) == shortcut
    assert shortcut.read_text(encoding="utf-8") == ("[InternetShortcut]\nURL=https://example.com\n")

    markdown = tmp_path / "saved.md"
    page._save_link("https://example.com/x", str(markdown))
    assert "](https://example.com/x)" in markdown.read_text(encoding="utf-8")

    text = tmp_path / "saved.txt"
    page._save_link("https://example.com/y", str(text))
    assert text.read_text(encoding="utf-8") == "https://example.com/y\n"
