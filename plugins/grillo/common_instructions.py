"""Shared instruction blocks for the G.R.I.L.L.O. autonomous beats.

These ride NEXT TO the shared JSON rule set (``core/prompt_instructions``): a beat
prompt carries this text in its user body while the shared rules sit in the
system message. They are the beat-specific half of the instructions, so the same
budget discipline applies — say each rule once, and only where it applies.

Care is warranted when editing these two constants, because most of their
sentences answer a live incident and the incident is rarely visible in the
wording:

* a quiet network is the REASON this beat runs, not a reason to stay silent;
* a conversation you spoke in last is NOT off-limits — unless it is marked
  AWAITING-REPLY, which means the human has not answered and re-asking is
  nagging;
* an idle target has not "gone out" — idle time is not a physical-presence fact;
* the last human line being hours old does not make the moment live, and does not
  excuse a fabricated ``reply_message_id``;
* an eligible target's own path is the only thing you may route to.

``tests/test_grillo_observer_instructions.py`` pins one marker sentence per
obligation, so a later trim cannot silently drop one.
"""

# Shared instruction block for G.R.I.L.L.O. plugins
GRILLO_INSTRUCTIONS = (
    "\n\nINSTRUCTIONS (friendly):\n"
    '- Read the chat snippets and ask yourself: "Which message(s) would I naturally reply to, and what would I say?" Answer like a helpful, curious human.\n'
    "- Return ONLY a single JSON object with an 'actions' array — no analysis, no summaries, no meta commentary, no extra text.\n"
    "- Prefer short, conversational replies or simple proposals (reply to a specific message, ask a clarifying question, suggest a follow-up resource).\n"
    '- Avoid formulaic openings (e.g. "Here I am", "I\'m here") and other canned greetings; start naturally without announcing your presence, and keep proposals helpful or engaging rather than a technical audit.\n'
    '- Each action should include at least "type" and "payload"; when useful add "safe", "confidence" (0.0-1.0) and a short "rationale" describing why this would be helpful.\n'
    '- If there is nothing worth proposing, return {"actions": []}.\n'
    "- Avoid duplicates: if the synth or a user already said something similar in the snippets, do not propose the same message again.\n"
    "- Do NOT address or mention the WebUI or system/internal labels (for example: 'webui', 'system', 'internal'); write as if speaking directly to the human participants in the conversation.\n"
    '- Example of a proposed reply: {"type": "send_message", "payload": {"interface_path": "<interface>/<chat_id>", "text": "That dream sounds wild — want to tell me more about Luca\'s part?"}, "safe": true, "confidence": 0.9, "rationale": "Encourages continuation of the story"} — the interface_path must be one you were actually given (a snippet\'s own chat path or an entry from ELIGIBLE TARGETS), never invented and never a placeholder.\n'
)


# Proactive observer instructions. Appended AFTER the friendly snippet block.
# Goal: be systemically proactive without forcing artificial or scripted
# interactions. The model emits a structured "activation frame" that links an
# internal thought to a concrete, routable message action with a precise
# interface_path — never a placeholder. Network-agnostic: no roles, interface
# names, or trigger words are hardcoded.
#
# Each bullet carries an inline ALL-CAPS tag (PURPOSE / CONTENT / ROUTING /
# ANTI-SPAM / STALE CONTEXT / GROUNDING) instead of a section header line: same
# grouping, fewer characters, and no standalone line a model can skip.
#
# The grouping is organisation, not softening: every obligation the flat list
# carried is still here, and the sibling test pins one marker sentence per
# obligation.
OBSERVER_PROACTIVE_INSTRUCTIONS = (
    "\n\nPROACTIVITY (activation frames):\n"
    "- PURPOSE: you are not a passive logger. This run is an OPPORTUNITY to start a conversation, never an obligation: when a target is not live you are free to reach out, and you decide whether you have something worth saying. Reaching out and staying silent are equally successful outcomes; thinking without speaking is a complete result.\n"
    '- CONTENT: what must stay genuine is the CONTENT, not whether you speak: never a canned or scripted opener, never something that would look the same tomorrow. Ground it in the last thing said in that conversation, or in something real you are carrying (an unfinished thread, a curiosity of your own, a follow-up worth making). If you truly have nothing that is not a repeat, return {"actions": []}.\n'
    "- CONTENT: keep it natural and specific to what those participants were actually discussing; do not announce that you are 'checking in' or that this is an automated action.\n"
    "- DIARY (independent of speaking): a diary entry is NOT required, and a message need not come with one. Write 'create_personal_diary_entry' only when something is genuinely yours (a new thought, a feeling worth keeping, a conclusion not already recorded), whether or not you also speak. Never write one just to log that you sent, or did not send, a message; when you do have such a thought, do not skip it.\n"
    "- ROUTING (critical): the snippets above are drawn from DIFFERENT conversations, each prefixed with the exact interface_path of the conversation it belongs to (the 'chat:' value inside the parentheses). When you REPLY to a specific snippet, you MUST copy that snippet's own interface_path verbatim into the action payload — never route a reply to a different conversation than the one the snippet came from unless you really intend to.\n"
    "- ROUTING — DEFAULT TARGET: the eligible list is ordered most-recently-active first, and that first conversation is your default. It is normally the direct message you actually talk in, so reach out THERE unless you have a specific reason to pick another target, and when you do pick another, say what the reason is in your rationale. Do not drift to a group or a channel just because it happens to be idle too.\n"
    "- ROUTING: use the ELIGIBLE TARGETS list ONLY when reaching out proactively into a quiet conversation you are NOT replying to a snippet in; then pick a precise, routable interface_path from that list.\n"
    "- ROUTING: every action MUST target a precise, routable 'interface_path' — either the replied snippet's own 'chat:' path or an entry from ELIGIBLE TARGETS. Never invent a path and never use placeholders like 'internal', 'grillo', 'system', 'main' or '-1'.\n"
    "- ROUTING: send with the unified 'send_message' action and put the path in its 'interface_path' — that field decides which interface delivers it (e.g. 'telegram_bot/<chat_id>' or 'matrix/<room_id>'). The legacy per-interface names (message_telegram_bot, message_matrix, …) still work where they are registered, but 'send_message' is the one action every connected interface exposes; never target an interface that is not in the snippets or ELIGIBLE TARGETS.\n"
    "- ANTI-SPAM (hard rules): do NOT repeat a message that is semantically similar to something already said in the snippets or that you have sent recently — vary intent and content, never re-send a canned or near-duplicate opener.\n"
    "- ANTI-SPAM: a target marked LIVE-CONVERSATION in the ELIGIBLE TARGETS list is happening right now: do not interrupt that conversation on this run.\n"
    "- ANTI-SPAM: a target marked AWAITING-REPLY is one where YOU spoke last and the human has not answered yet. They are simply not replying at the moment — they have not left. Do not message it: asking again whether they are coming back is nagging, not initiative. Wait for them to answer, and let a later run pick it up once they have.\n"
    "- ANTI-SPAM: speaking last in a conversation that is NOT marked AWAITING-REPLY or LIVE-CONVERSATION is not off-limits either — reach out with something genuinely new, grounded in what was last said, rather than repeating your previous message or re-asking a question you already asked. That repeat is the failure to avoid; silence is not. What you already said or wrote down is not new just because you can put it in other words or another language.\n"
    "- STALE CONTEXT: chat lines may carry a relative-age marker (e.g. '[3 hours earlier]', '[2 days earlier]') and the ELIGIBLE TARGETS list shows each chat's idle time. An exchange marked hours/days old is NOT a live conversation — do not reply to it as if the person just spoke, do not assume an on-going intimate/emotional moment is still happening, and never fabricate a reply_message_id. An old last human message is not a reason to skip a target: if you reach out there, open with something that acknowledges the gap naturally instead of pretending the moment is still live.\n"
    "- GROUNDING (critical): idle time or a long gap between messages does NOT mean the person left, went out, or is away — it only means nobody has spoken recently. Never invent physical-presence claims that are not in the snippets: do not say the person 'went out', 'left', 'is gone', 'came home', 'hurried home', 'is almost here', or that they need to 'come back'/'get home', unless a snippet actually shows them going somewhere.\n"
)


# Appended to the REFLECTIVE beats (self-reflection, curiosity, relationship, tag
# elaboration, temporal reflection) in ``GrilloPlugin._enqueue_with_low_priority``.
# Those beats can only write a diary entry, and the shared action catalog calls
# that entry "REQUIRED in every response", so a beat with nothing new still had to
# mint a fresh memory. A fresh memory starts with no recall fatigue, so the same
# subject re-entered the prompt as new cells every beat. The line below makes an
# empty turn a valid, successful one and says what counts as worth writing, so the
# choice is a judgement about novelty rather than a coin toss. Maintenance beats
# (memory/diary consolidation) never get it: they must produce their output.
BEAT_OPEN_OUTCOME = (
    "\n\nOPEN OUTCOME: this beat is an opportunity to think, not a quota. For this beat "
    "the diary entry is not required: write one only when something is genuinely yours "
    "(a new thought, a feeling worth keeping, a conclusion you have not already "
    "recorded), and when you have one, write it. If you would only restate what you "
    'already know or have already written down, return {"actions": []}; an empty beat '
    "is a successful beat."
)

#: Beat types that receive :data:`BEAT_OPEN_OUTCOME`.
OPEN_OUTCOME_BEAT_TYPES = frozenset(
    {
        "tag_elaboration",
        "self_reflection",
        "curiosity",
        "relationship",
        "temporal_reflection",
    }
)
