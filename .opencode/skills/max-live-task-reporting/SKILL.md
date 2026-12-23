---
name: max-live-task-reporting
description: Emit concise, verified milestone reports for Max operator tasks, suitable for local Ergo speech.
---

# Max live task reporting

After each meaningful completed step or phase, emit exactly one standalone line
using this format in your normal assistant output:

MAX_REPORT: {"step":"1","status":"completed","say":"I created and verified the mission folder."}

Use status completed, blocked, or failed. The step is the original step number
or a short stable phase identifier (at most 24 characters). The say field is
one natural spoken sentence (maximum 180 characters), in the user's language.
Report only after actual tool evidence, or state the exact blocker. Do not
report reasoning, raw tool arguments, credentials, personal record content,
or repetitive intermediate observations. Do not report a phase twice.
Never claim success before verification. Write normal final results separately.
Max converts the structured text to local Ergo speech; do not call TTS,
play audio in the shell, or create a secondary agent. Conversation stays with
Gemini Live. Keep background work going while Max's speaker plays the report.
