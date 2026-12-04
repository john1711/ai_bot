# Agentic AI Bot (GPT-4o)

A tool-using AI agent with a streaming web chat UI. GPT-4o plans its steps, calls tools (several in parallel when it can), reads the results and repeats until it can answer. You can watch each tool call happen live in the UI.

## Quick start (Windows)

```powershell
cd c:\work\AI_BOT
# 1. Put your key and database URL in .env:
#      OPENAI_API_KEY=sk-...
#      DATABASE_URL=postgresql://postgres:PASSWORD@localhost:5432/ai_bot
# 2. Create the database and tables (once):
.\.venv\Scripts\python.exe setup_db.py
# 3. Run:
.\.venv\Scripts\python.exe run.py
```

This opens http://localhost:8000.

First-time setup on a new machine:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
copy .env.example .env   # then edit .env
.\.venv\Scripts\python.exe setup_db.py
```

Needs a PostgreSQL server (9.5+) you can reach — by default a local one on port 5432.

## Tools

| Tool | What it does |
|---|---|
| `web_search` | Live web search via OpenAI's search model (same API key) |
| `fetch_webpage` | Reads a URL's text (private and local network addresses are blocked) |
| `search_wikipedia` | Wikipedia article summaries (set `BOT_CONTACT` in `.env`) |
| `get_weather` | Current weather plus a 3-day forecast (Open-Meteo, no key) |
| `calculator` | Safe, exact math evaluation |
| `get_current_time` | Time in any IANA timezone |
| `save_note` / `read_notes` / `delete_note` | Long-term memory stored in the `notes` table |

## Adding your own tool

1. Write an `async def my_tool(...)` in [app/tools.py](app/tools.py).
2. Add its JSON schema to `TOOL_SCHEMAS` and its function to `TOOLS`.
3. Optionally add an icon and label in `TOOL_META` in [static/app.js](static/app.js).

## Project layout

```
app/main.py    FastAPI server: /api/chat streams Server-Sent Events
app/agent.py   Agent loop: streaming, tool calls, multi-step reasoning
app/tools.py   Tool implementations and schemas
app/db.py      PostgreSQL connection pool and schema
app/store.py   Conversation rows
app/files.py   Upload extraction and file rows
static/        Chat UI (HTML/CSS/JS, Markdown and code highlighting)
setup_db.py    Creates the database/tables and imports old JSON data
```

## Where data is stored

Everything lives in PostgreSQL, in the database named by `DATABASE_URL`:

| Table | Contents |
|---|---|
| `conversations` | One row per chat: `id`, `title`, `created_at`, `updated_at`, and `messages` as `jsonb` (the full history including tool calls) |
| `files` | One row per upload: metadata plus the extracted `text` for documents |
| `notes` | The agent's long-term memory. Titles are unique case-insensitively, so saving an existing title overwrites it |

Image binaries are the one thing still on disk, in `data/files/<id>.jpg|.png`; the `files` row holds
the filename in `stored`. Serving an image is then a plain file response instead of a multi-megabyte
round trip through the database.

`setup_db.py` creates the database if it doesn't exist, creates the tables, and imports anything
found in the old `data/conversations/`, `data/files/` and `data/notes.json`. It skips rows that are
already there, so it's safe to re-run, and it never deletes the JSON files.

## Chatting about documents

Attach files with the paperclip button, by dragging them onto the window, or by pasting into the message box. Supported formats: PDF, Word (.docx), Excel (.xlsx), PowerPoint (.pptx), and text-like files (txt, md, csv, json, html, code). Files can be up to 20 MB, with up to 10 per message.

- Text is extracted when you upload, with page, slide and sheet markers, and stored in the `files` table.
- Short documents (up to about 24k characters each, 60k in total) are sent to GPT-4o in full.
- For longer documents the model gets the beginning, plus two tools: `search_document` (keyword search) and `read_document` (read from a character offset). It uses them to find the relevant parts.
- Sending files without a message asks for a summary.
- Documents stay available for follow-up questions in the same chat. Deleting the chat deletes its files.
- Scanned PDFs (images with no text layer) can't be read yet.

## Asking about images

Attach PNG, JPG, WebP or GIF images the same way as documents, or paste a screenshot straight into the message box. GPT-4o sees the image itself, so you can ask it to describe a photo, read text from a screenshot, check a receipt, explain a chart or diagram, and so on.

- Images are auto-rotated and downscaled to at most 2048 px on the longest side, then re-encoded. Re-encoding also strips metadata such as GPS location. They're stored in `data/files/`.
- They stay visible to the model for follow-up questions in the same chat. Each turn resends them, which costs more tokens than plain text.
- Click an image in the chat to view it full size (Esc closes it). Sending images without a message asks for a description.

## Voice input

Click the microphone button, or press **Ctrl+Shift+Space**, and speak. A timer and level meter show that it's listening. Click ■ (or press the shortcut again) to finish, or press **Esc** to cancel. The recording is transcribed by OpenAI (`TRANSCRIBE_MODEL`, default `gpt-4o-mini-transcribe`) and the text goes into the message box, so you can check or edit it before pressing Enter.

- The browser asks for microphone permission the first time. This works on `localhost`; other hosts need HTTPS.
- Recordings are sent straight to OpenAI and aren't saved. They stop automatically after 5 minutes.
- Most languages are detected automatically.

## Read-aloud (Ruth talks back)

- **Auto-read** (top right): when it's on, every new reply is read aloud as soon as it finishes. The setting is remembered in your browser.
- **Read aloud** under any reply, including old ones, plays it on demand. Click **Stop** or press **Esc** to stop.
- Speech also stops when you send a new message, start voice input, or switch chats.
- **Voice picker** (the button showing the voice name, top right): choose from 13 voices (alloy, ash, ballad, cedar, coral, echo, fable, marin, nova, onyx, sage, shimmer, verse). Press ▶ to hear a sample first. Samples are kept for the session, so replaying one is free. Your choice is saved in this browser and used for read-aloud and hands-free.
- Speech comes from OpenAI text-to-speech (`TTS_MODEL`, default `gpt-4o-mini-tts`). `TTS_VOICE` in `.env` sets the default voice for browsers that haven't picked one (default `coral`). Optional `TTS_INSTRUCTIONS` sets the speaking style.
- Code blocks, URLs and Markdown symbols are skipped. Replies are spoken in chunks: a short first chunk so speech starts quickly, and the next chunk is prepared while the current one plays.

## Hands-free mode

Click **Hands-free** (top right) to have a spoken conversation with no clicks or typing:

1. Ruth starts listening. Just talk.
2. When you pause for about 1.5 seconds, your words are transcribed and sent automatically.
3. Ruth answers out loud (whether or not Auto-read is on), then starts listening again.

- To exit, press **Esc** or click Hands-free again. It also pauses itself if you say nothing for 8 seconds, if it can't make out speech three times in a row, or if a reply fails.
- Clicking the mic while Ruth is speaking interrupts her and starts listening right away.
- Pause detection uses the microphone level and adjusts to background noise. In a very noisy room it may not detect your pauses; click ■ to send manually.
- Hands-free isn't remembered between page loads, so the mic never turns on by itself when you open the app.

Note on the read-aloud voice: `gpt-4o-mini-tts` is an AI voice model, and with a casual tone instruction it sometimes *answered* a question in the text instead of reading it (e.g. "What is 12 × 8?" came out as "Twelve times eight is ninety-six"). The default `TTS_INSTRUCTIONS` therefore tells it to read the text word for word. If you set your own `TTS_INSTRUCTIONS`, keep that part.

## Chat history

Every conversation, including its tool calls, is saved as a row in the `conversations` table and listed in the sidebar, grouped by date. After the first reply, `gpt-4o-mini` gives each chat a short title (set `TITLE_MODEL` in `.env` to change the model). You can search, rename or delete chats from the sidebar, and reopen any of them to keep chatting. The open chat's id is kept in the URL (`#<id>`), so reloading the page brings you back to it.

API: `GET /api/conversations`, `GET|PATCH|DELETE /api/conversations/{id}`.
