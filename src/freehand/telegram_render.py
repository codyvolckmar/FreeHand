"""Render a Freehand conversation using Telegram's rich messages and live drafts."""
from __future__ import annotations

from html import escape
from html.parser import HTMLParser
from pathlib import Path
import re
import secrets
import time
from urllib.parse import urlsplit
from typing import Any, Callable

from markdown_it import MarkdownIt


# Leave room for the legacy Bot API's 4096-character message limit, including section headings.
MESSAGE_LIMIT = 3500
DRAFT_INTERVAL = 0.65
MARKDOWN = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})([^\n]*)$")


def text_units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def split_prefix(text: str, limit: int) -> tuple[str, str]:
    """Split on a line or word where possible, without losing text or splitting a Unicode character."""
    size, end = 0, 0
    for char in text:
        size += 2 if ord(char) > 0xffff else 1
        if size > limit:
            break
        end += 1
    if end < len(text):
        for delimiter in ("\n", " "):
            cut = text.rfind(delimiter, end // 2, end)
            if cut >= 0:
                end = cut + 1
                break
    return text[:end], text[end:]


def open_fence(text: str, opening: str = "") -> str:
    for line in text.splitlines():
        match = FENCE.fullmatch(line)
        if match:
            fence, rest = match.groups()
            if opening:
                previous = FENCE.fullmatch(opening)
                if previous and fence[0] == previous[1][0] and len(fence) >= len(previous[1]) and not rest.strip():
                    opening = ""
            else:
                opening = fence + rest
    return opening


def chunk_markdown(text: str):
    """Keep a long code block formatted across Telegram's message boundaries."""
    opening = ""
    while text:
        prefix = opening + "\n" if opening else ""
        # A closing fence may need to be inserted at the end of the chunk.
        part, text = split_prefix(text, MESSAGE_LIMIT - text_units(prefix) - 64)
        if not part:
            part, text = split_prefix(text, MESSAGE_LIMIT - 64)
            prefix, opening = "", ""
        opening = open_fence(part, opening)
        suffix = ""
        if opening and text:
            match = FENCE.fullmatch(opening)
            suffix = "\n" + match[1] if match else ""
        yield prefix + part + suffix


def allowed_link(value: str) -> bool:
    try:
        return urlsplit(value).scheme.lower() in ("http", "https", "mailto", "tel")
    except ValueError:
        return False


class TelegramHTML(HTMLParser):
    """Translate parsed Markdown to rich Telegram HTML, or to the older inline-entity subset."""

    RICH = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "pre", "code", "strong", "em", "s", "blockquote",
            "ul", "ol", "li", "table", "tr", "td", "th", "br", "hr"}
    INLINE = {"strong": "b", "em": "i", "s": "s", "code": "code", "pre": "pre", "blockquote": "blockquote"}

    def __init__(self, rich: bool) -> None:
        super().__init__(convert_charrefs=True)
        self.rich = rich
        self.parts: list[str] = []
        self.tags: list[tuple[str, str]] = []
        self.lists: list[int | None] = []
        self.table = False
        self.cells = 0
        self.in_cell = False

    def handle_data(self, data: str) -> None:
        if not self.table or self.in_cell:
            self.parts.append(escape(data, quote=False))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrs_ = dict(attrs)
        end = ""
        if tag == "img":
            # Telegram cannot read local paths; do not cause an automatic fetch of model-supplied URLs.
            alt, address = attrs_.get("alt") or "Image", attrs_.get("src") or ""
            if allowed_link(address):
                self.parts.append(f'<a href="{escape(address, quote=True)}">{escape(alt)}</a>')
            else:
                self.parts.append(escape(f"{alt} ({address})"))
            return
        if tag == "a":
            address = attrs_.get("href") or ""
            if allowed_link(address) and not self.table:
                self.parts.append(f'<a href="{escape(address, quote=True)}">')
                end = "</a>"
        elif self.rich:
            if tag in self.RICH:
                extra = ""
                if tag == "code" and re.fullmatch(r"language-[\w.+-]+", attrs_.get("class") or ""):
                    extra = f' class="{escape(attrs_["class"], quote=True)}"'
                if tag == "ol" and str(attrs_.get("start") or "").isdigit():
                    extra = f' start="{attrs_["start"]}"'
                if tag in ("br", "hr"):
                    self.parts.append(f"<{tag}/>")
                    return
                self.parts.append(f"<{tag}{extra}>")
                end = f"</{tag}>"
        elif tag == "table":
            self.table = True
            self.parts.append("\n<pre>")
            end = "</pre>\n"
        elif self.table:
            if tag == "tr":
                self.cells = 0
                end = "\n"
            elif tag in ("td", "th"):
                self.in_cell = True
                if self.cells:
                    self.parts.append(" | ")
                self.cells += 1
        elif tag in self.INLINE:
            name = self.INLINE[tag]
            extra = ""
            if tag == "code" and re.fullmatch(r"language-[\w.+-]+", attrs_.get("class") or ""):
                extra = f' class="{escape(attrs_["class"], quote=True)}"'
            self.parts.append(f"<{name}{extra}>")
            end = f"</{name}>"
        elif tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.parts.append("<b>")
            end = "</b>\n"
        elif tag == "p":
            end = "\n"
        elif tag == "br":
            self.parts.append("\n")
            return
        elif tag == "hr":
            self.parts.append("\n────────\n")
            return
        elif tag in ("ul", "ol"):
            start = attrs_.get("start") or "1"
            self.lists.append(int(start) if tag == "ol" and start.isdecimal() else None)
        elif tag == "li":
            number = self.lists[-1] if self.lists else None
            bullet = f"{number}. " if number is not None else "• "
            self.parts.append("  " * max(0, len(self.lists) - 1) + bullet)
            if number is not None:
                self.lists[-1] += 1
            end = "\n"
        self.tags.append((tag, end))

    def handle_endtag(self, tag: str) -> None:
        if not self.tags:
            return
        opened, end = self.tags.pop()
        if opened != tag:
            # Markdown-it produces balanced HTML, except void tags that were handled above.
            self.tags.append((opened, end))
            return
        self.parts.append(end)
        if not self.rich and tag in ("ul", "ol") and self.lists:
            self.lists.pop()
        if tag in ("td", "th"):
            self.in_cell = False
        if tag == "table":
            self.table = False


def render_markdown(text: str, *, rich: bool = True) -> str:
    parser = TelegramHTML(rich)
    text = re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]|[\x00-\x08\x0b-\x1f\x7f]", "", text)
    parser.feed(MARKDOWN.render(text))
    parser.close()
    return "".join(parser.parts).strip()


def code_block(text: str) -> str:
    lengths = {char: max((len(run) for run in re.findall(re.escape(char) + "+", text)), default=0)
               for char in ("`", "~")}
    char = min(lengths, key=lengths.get)
    fence = char * max(3, lengths[char] + 1)
    return f"{fence}\n{text}\n{fence}"


class Waterfall:
    """Coalesce model deltas into live drafts and commit each thought, answer and tool step once.

    Only the outbound worker calls this object. The model stream merely queues events.
    """

    def __init__(self, call: Callable[..., Any], chat_id: int, error_type: type[Exception],
                 draft_changed: Callable[[int | None], None] = lambda _: None,
                 redact: Callable[[str], str] = lambda text: text,
                 preview_call: Callable[..., Any] | None = None) -> None:
        self.call, self.chat_id, self.error_type = call, chat_id, error_type
        self.preview_call = preview_call or call
        self.draft_changed = draft_changed
        self.redact = redact
        self.rich = True
        self.rich_drafts = True
        self.drafts = True
        self.kind: str | None = None
        self.text = ""
        self.fence = ""
        self.draft_id: int | None = None
        self.message_id: int | None = None
        self.last_preview = ""
        self.last_update = 0.0
        self.has_answer = False
        self.tool_path: Path | None = None
        self.tool_name = ""

    def _send(self, text: str) -> Any:
        text = self.redact(text)
        if self.rich:
            try:
                return self.call("sendRichMessage", chat_id=self.chat_id,
                                 rich_message={"html": render_markdown(text)})
            except self.error_type as exc:
                transient = getattr(exc, "transient", False) and getattr(exc, "code", None) != 429
                if getattr(exc, "code", None) not in (400, 404) and not transient:
                    raise
                if getattr(exc, "code", None) == 404 or transient:
                    self.rich = self.rich_drafts = False
        try:
            return self.call("sendMessage", chat_id=self.chat_id, text=render_markdown(text, rich=False),
                             parse_mode="HTML", link_preview_options={"is_disabled": True})
        except self.error_type as exc:
            if getattr(exc, "code", None) != 400:
                raise
            return self.call("sendMessage", chat_id=self.chat_id, text=text)

    def send(self, text: str) -> None:
        self.flush()
        for part in chunk_markdown(text):
            if part.strip():
                self._send(part)

    def begin(self, kind: str) -> None:
        if self.kind != kind:
            self.flush()
            self.kind = kind
            self.draft_id = secrets.randbelow(2**31 - 1) + 1
            self.draft_changed(self.draft_id)
            self.last_preview = ""
            self.last_update = 0

    def _formatted(self, text: str) -> str:
        prefix = "**💭 Thinking**\n\n" if self.kind == "reasoning" else ""
        return prefix + (self.fence + "\n" if self.fence else "") + text

    def append(self, kind: str, delta: str) -> None:
        if not delta:
            return
        self.begin(kind)
        self.text += delta
        # Persist completed chunks before the incoming draft would exceed Telegram's limits.
        while text_units(self._formatted(self.text)) > MESSAGE_LIMIT - 64:
            part, rest = split_prefix(self.text, MESSAGE_LIMIT - 128 - text_units(self.fence))
            if not part:
                part, rest = split_prefix(self.text, MESSAGE_LIMIT - 128)
                self.fence = ""
            formatted = self._formatted(part)
            opening = open_fence(part, self.fence)
            if opening:
                formatted += "\n" + FENCE.fullmatch(opening)[1]
            self._commit(formatted)
            self.text, self.fence = rest, opening
            self.draft_id = secrets.randbelow(2**31 - 1) + 1
            self.draft_changed(self.draft_id)
            self.last_preview, self.last_update = "", 0

    def tick(self, *, force: bool = False) -> None:
        if self.kind is None:
            return
        now = time.monotonic()
        if self.kind == "tool":
            head = f"**Running {self.tool_name}…**"
            try:
                if self.tool_path is not None:
                    with self.tool_path.open("rb") as output:
                        output.seek(max(0, self.tool_path.stat().st_size - 2600))
                        tail = output.read(2600).decode("utf-8", errors="replace")
                else:
                    tail = ""
            except OSError:
                tail = ""
            self.text = head + ("\n\n" + code_block(self.redact(tail)) if tail.strip() else "")
        text = self.redact(self._formatted(self.text)) if self.text.strip() else "Thinking…"
        if not force and (now - self.last_update < DRAFT_INTERVAL or
                          (text == self.last_preview and now - self.last_update < 10)):
            return
        if self.rich and self.rich_drafts and self.drafts:
            try:
                self.preview_call("sendRichMessageDraft", chat_id=self.chat_id, draft_id=self.draft_id,
                                  rich_message={"html": render_markdown(text)}, can_stop=True)
                self.last_preview, self.last_update = text, now
                return
            except self.error_type as exc:
                if self.preview_rate_limit(exc):
                    return
                if getattr(exc, "code", None) not in (400, 404) and not getattr(exc, "transient", False):
                    raise
                self.rich_drafts = False
                if getattr(exc, "code", None) == 404:
                    self.rich = False
        if self.drafts:
            try:
                self.preview_call("sendMessageDraft", chat_id=self.chat_id, draft_id=self.draft_id,
                                  text=render_markdown(text, rich=False), parse_mode="HTML", can_stop=True)
                self.last_preview, self.last_update = text, now
                return
            except self.error_type as exc:
                if self.preview_rate_limit(exc):
                    return
                if getattr(exc, "code", None) not in (400, 404) and not getattr(exc, "transient", False):
                    raise
                self.drafts = False
        try:
            self._edit(text, preview=True)
        except self.error_type as exc:
            if self.preview_rate_limit(exc):
                return
            if not getattr(exc, "transient", False):
                raise
            self.last_update = time.monotonic()
        else:
            self.last_preview, self.last_update = text, now

    def preview_rate_limit(self, exc: Exception) -> bool:
        if getattr(exc, "code", None) == 429:
            self.last_update = time.monotonic() + (getattr(exc, "retry_after", None) or 1)
            return True
        return False

    def _edit(self, text: str, *, preview: bool = False) -> None:
        call = self.preview_call if preview else self.call
        text = self.redact(text)
        html = render_markdown(text, rich=False)
        fields = {"chat_id": self.chat_id, "text": html, "parse_mode": "HTML",
                  "link_preview_options": {"is_disabled": True}}
        method = "editMessageText" if self.message_id is not None else "sendMessage"
        if self.message_id is not None:
            fields["message_id"] = self.message_id
        try:
            result = call(method, **fields)
        except self.error_type as exc:
            if getattr(exc, "code", None) != 400:
                raise
            if "not modified" in str(exc).lower():
                return
            fields.pop("parse_mode", None)
            fields["text"] = text
            result = call(method, **fields)
        if self.message_id is None and isinstance(result, dict):
            self.message_id = result.get("message_id")

    def _commit(self, text: str) -> None:
        if self.message_id is not None:
            self._edit(text)
        else:
            self._send(text)
        self.message_id = None

    def flush(self) -> None:
        if self.kind is not None and self.text.strip():
            self._commit(self._formatted(self.text))
            if self.kind == "answer":
                self.has_answer = True
        elif self.message_id is not None:
            self._edit("Thinking complete." if self.kind == "reasoning" else "Continuing…")
        self.kind, self.text, self.fence = None, "", ""
        self.tool_path, self.tool_name = None, ""
        self.draft_id, self.message_id = None, None
        self.last_preview = ""
        self.draft_changed(None)

    def event(self, kind: str, data: dict[str, Any]) -> None:
        if kind == "model_call":
            self.flush()
            self.has_answer = False
            self.begin("reasoning")
        elif kind == "stream":
            event, body = data.get("event"), data.get("data") or {}
            if event == "response.reasoning_summary_text.delta":
                self.append("reasoning", str(body.get("delta") or ""))
            elif event == "response.output_text.delta":
                self.append("answer", str(body.get("delta") or ""))
            elif event in ("response.reasoning_summary_part.done", "response.completed"):
                self.flush()
        elif kind == "tool_start":
            args = data.get("args") or {}
            command = str(args.get("command") or args)
            self.send(f"**🛠 {data.get('name', 'Tool')}**\n\n" + code_block(command))
            if data.get("output"):
                self.begin("tool")
                self.tool_path = Path(data["output"])
                self.tool_name = str(data.get("name") or "tool")
        elif kind == "tool_end":
            result = str(data.get("result") or "")
            title = f"**Tool result · {data.get('name', 'tool')}**"
            if self.kind == "tool":
                # Replace the preview with the final result, without committing a redundant running-output block.
                piece, result = split_prefix(result, MESSAGE_LIMIT - 256)
                self._commit(title + "\n\n" + code_block(piece))
                self.text = ""
            else:
                self.flush()
                if not result:
                    self._send(title + " · done")
            self.flush()
            while result:
                piece, result = split_prefix(result, MESSAGE_LIMIT - 256)
                self._send(title + "\n\n" + code_block(piece))
        elif kind == "turn_end":
            self.flush()
            status, summary = data.get("status"), data.get("summary") or ""
            if status in ("replied", "done"):
                if summary and not self.has_answer:
                    self.send(str(summary))
                self.send(f"✓ Turn complete{data.get('receipt', '')}")
            else:
                self.send(f"**{str(status or 'Stopped').replace('_', ' ').capitalize()}**\n\n{summary}")
            self.has_answer = False
        elif kind == "retry":
            self.flush()
            self.send(f"↻ Retrying · {data.get('reason', 'connection interrupted')}")
        elif kind == "compaction_start":
            self.send("Compacting context…")
        elif kind in ("compaction", "compaction_failed"):
            self.send("Context compacted." if kind == "compaction" else "Context compaction failed.")
        elif kind == "transcript_edit":
            self.send(f"Context updated · {data.get('tokens_before') or '?'} → "
                      f"{data.get('tokens_after_est') or '?'} tokens")
        elif kind == "agent_mail":
            for message in data.get("messages") or []:
                self.send(f"**Agent · {message.get('sender', 'worker')}**\n\n{message.get('text', '')}")
        elif kind in ("notice", "local_inference", "transport_fallback"):
            self.send(str(data.get("message") or data.get("text") or ""))
        elif kind == "terminal_user":
            self.send("**👤 Terminal**\n\n" + str(data.get("text") or ""))
