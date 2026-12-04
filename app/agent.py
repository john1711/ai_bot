"""The agent loop: GPT-4o plans, calls tools, reads results, and repeats until it can answer."""

import asyncio
import datetime as dt
import os
from typing import AsyncIterator

from openai import AsyncOpenAI

from . import files
from .tools import TOOL_SCHEMAS, run_tool

SYSTEM_PROMPT = """You are {name}, an autonomous AI agent with access to tools.

How you work:
- Break the user's request into steps. Use tools whenever they give a more accurate or current answer
  than your own knowledge (news, prices, weather, facts you are unsure of, exact math, the time).
- You may call several tools in one step (they run in parallel) and chain tools across steps,
  e.g. web_search -> fetch_webpage to read a source before answering.
- If a tool fails, adapt: try another query or another tool.
- When the user shares a lasting preference or fact about themselves, or asks you to remember
  something, store it with save_note. Check read_notes when past context might help.
- Cite sources as Markdown links when you used the web.
- The user may attach documents. Base answers about them on their actual content and mention
  page/slide/sheet numbers when the text has them. For long documents, use search_document and
  read_document instead of guessing; files from earlier messages remain available by file_id.
- The user may attach images; you can see them. Describe, read text from, or analyze them as asked,
  and say so when something in an image is unclear rather than inventing details.
- Answer in clear, well-structured Markdown. Be concise unless asked for detail.
- Do not use LaTeX (the chat cannot render it). Write math as plain text, e.g. 9.00 + 3.75 = 12.75,
  or in a code block for longer formulas.

Current date and time: {now}"""


_API_KEYS = ("role", "content", "tool_calls", "tool_call_id", "name")


def _api(message: dict) -> dict:
    """Drop UI-only fields (display text, attachment info) before sending to OpenAI,
    and turn attached image ids into image inputs."""
    out = {k: v for k, v in message.items() if k in _API_KEYS}
    if message.get("images"):
        parts = [{"type": "text", "text": message["content"]}]
        for file_id in message["images"]:
            url = files.image_data_url(file_id)
            if url:
                parts.append({"type": "image_url", "image_url": {"url": url, "detail": "auto"}})
            else:
                parts[0]["text"] += "\n[One attached image is no longer available.]"
        out["content"] = parts
    return out


def _preview(text: str, limit: int = 4000) -> str:
    return text if len(text) <= limit else text[:limit] + "\n...[truncated]"


class Agent:
    def __init__(self):
        self.model = os.getenv("OPENAI_MODEL", "gpt-4o")
        self.name = os.getenv("BOT_NAME", "Ruth")
        self.max_steps = int(os.getenv("AGENT_MAX_STEPS", "8"))
        self._client = None

    @property
    def client(self) -> AsyncOpenAI:
        if self._client is None:
            if not os.getenv("OPENAI_API_KEY"):
                raise RuntimeError("OPENAI_API_KEY is not set. Add it to the .env file and restart the server.")
            self._client = AsyncOpenAI()  # reads OPENAI_API_KEY from the environment
        return self._client

    async def make_title(self, first_message: str) -> str:
        """Ask a small model for a short conversation title."""
        resp = await self.client.chat.completions.create(
            model=os.getenv("TITLE_MODEL", "gpt-4o-mini"),
            messages=[
                {"role": "system", "content": "Write a short title (2-6 words) for a chat that starts with "
                 "the user's message below. Reply with the title only: no quotes, no trailing period."},
                {"role": "user", "content": first_message[:2000]},
            ],
            max_tokens=20,
            temperature=0.3,
        )
        return (resp.choices[0].message.content or "").strip().strip('"\'').strip()[:80]

    def _system(self) -> dict:
        now = dt.datetime.now().astimezone().strftime("%A, %d %B %Y, %H:%M %Z")
        return {"role": "system", "content": SYSTEM_PROMPT.format(name=self.name, now=now)}

    async def run(self, history: list, user_message: str, user_meta: dict | None = None) -> AsyncIterator[dict]:
        """Run one user turn. Yields UI events. `history` is only updated if the turn completes,
        so an error or a cancelled request never leaves a half-finished tool exchange behind.
        `user_meta` is stored on the user message for the UI but never sent to the model."""
        turn = [{"role": "user", "content": user_message, **(user_meta or {})}]

        for step in range(1, self.max_steps + 1):
            yield {"type": "step", "step": step}
            stream = await self.client.chat.completions.create(
                model=self.model,
                messages=[self._system(), *(_api(m) for m in [*history, *turn])],
                tools=TOOL_SCHEMAS,
                temperature=0.4,
                stream=True,
            )

            content, calls = "", {}
            async for chunk in stream:
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta
                if delta.content:
                    content += delta.content
                    yield {"type": "token", "content": delta.content}
                for tc in delta.tool_calls or []:
                    slot = calls.setdefault(tc.index, {"id": "", "name": "", "arguments": ""})
                    if tc.id:
                        slot["id"] = tc.id
                    if tc.function and tc.function.name:
                        slot["name"] += tc.function.name
                    if tc.function and tc.function.arguments:
                        slot["arguments"] += tc.function.arguments

            tool_calls = [calls[i] for i in sorted(calls)]
            message = {"role": "assistant", "content": content or None}
            if tool_calls:
                message["tool_calls"] = [
                    {"id": c["id"], "type": "function",
                     "function": {"name": c["name"], "arguments": c["arguments"] or "{}"}}
                    for c in tool_calls
                ]
            turn.append(message)

            if not tool_calls:
                history.extend(turn)
                return

            for c in tool_calls:
                yield {"type": "tool_start", "id": c["id"], "name": c["name"], "arguments": c["arguments"]}
            results = await asyncio.gather(*(run_tool(c["name"], c["arguments"]) for c in tool_calls))
            for c, result in zip(tool_calls, results):
                turn.append({"role": "tool", "tool_call_id": c["id"], "content": result})
                yield {"type": "tool_end", "id": c["id"], "name": c["name"],
                       "result": _preview(result), "error": result.startswith("Error")}

        note = f"\n\n_I stopped after {self.max_steps} steps. Ask me to continue if you need more._"
        turn.append({"role": "assistant", "content": note})
        history.extend(turn)
        yield {"type": "token", "content": note}
