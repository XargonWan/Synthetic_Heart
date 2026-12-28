# Voice tag translation plan

Date: 2026-12-23

Status: implemented on 2026-12-23

Implementation landmarks:

- Canonical vocabulary, parser and plain rendering: `core/voice_tags/canonical.py`
- Dialect resolution and translation entry point: `core/voice_tags/registry.py`
- Adapters: `core/voice_tags/adapters/{fish,kitten,plain}.py`
- Conditional prompt block: `core/voice_tags/prompt.py`, injected as `voice_delivery_tags`
  by `core/action_parser.py` and rendered by `core/prompt_engine.py`
- Engine declaration: `VoxEngineBase.voice_tag_dialect()` in `plugins/vox_base.py`;
  `ExternalVoxEngine` maps protocol `fish` to `fish` and protocol `kitten` to `kitten`.
- Per-candidate dispatch: `plugins/vox_plugin/vox_plugin.py` translates parsed canonical
  text for the model actually selected, including fallback and language-override candidates.
- Compatibility shim: `core/fish_voice_tags.py` re-exports the canonical vocabulary and prompt builder.
- Tests: `tests/test_voice_tags.py` and `tests/test_fish_voice_tags.py`

## Decision

Keep Fish Audio inline delivery tags as the one canonical speech markup that the model writes. Every Vox synthesis path keeps that canonical text until the last moment, then a Core adapter translates it into the selected TTS engine's native markup. If the engine has no inline markup, the adapter receives the text and degrades safely to plain speech.

This stays in Core. It is not a new Vox plugin and does not require each engine to generate prompt text or parse Fish syntax. An engine only declares which native dialect it speaks. The parser, vocabulary, prompt block and adapters live in Core, beside the existing Vox dispatch path.

Fish is the right canonical side of the conversion because it is already proven in live use, has the fullest vocabulary (49 emotions, tone cues, sounds, pauses and scoped spans), and is free-form enough to preserve anything the model writes today. Converting Fish to a smaller dialect is lossy. Converting a smaller dialect to Fish would invent detail the model never expressed, so the model should never be asked to write Kitten, ElevenLabs or plain text directly.

## What existed before implementation

- `core/fish_voice_tags.py` held the Fish vocabulary and `fish_voice_tags_block()`.
- `core/action_parser.py` added the block under the `fish_voice_tags` injection key.
- `core/prompt_engine.py` rendered it under `[Voice delivery tags]`.
- `plugins/vox_plugin/vox_plugin.py` preserved bracket tags and scoped tags only when the target candidate reported `supports_inline_speech_tags()` and `supports_scoped_speech_tags()`, and stripped them for every other engine.
- `core/external_endpoints/bridges/vox_bridge.py` reported Fish support by protocol and scoped support by Fish model tier. These hooks were the input to the generalized adapter selection.

The prompt block is a conditional static context injection, so changing its vocabulary or gate does not touch the instruction budget fixtures. The implemented key is `voice_delivery_tags`; the old `fish_voice_tags` key remains only as an import-compatible function alias in `core/fish_voice_tags.py`.

## Native formats in scope

These are the formats confirmed on 2026-12-23. Do not infer a tag format from an engine name. Unknown engines default to plain text.

| Target | Native delivery markup | Notes |
| --- | --- | --- |
| Fish Audio (`fish`) | `[happy]`, `[sighing]`, `[break]`; `<whisper>...</whisper>` and six other scoped spans | Canonical format. Scoped spans only on `s3-pro`, `s3-pro-free`, `drama-3`; bracket cues on every tier. Older S1 parenthesis cues are not canonical and retire 2026-12-31. |
| Kitten TTS 2 (`kitten`) | One leading `[emotion]` from 10 values; inline `<sound>` from 10 values; `(((word or phrase)))` emphasis | Only the full Kitten TTS 2 model supports this (`kitten-tts-2-latest`). Kitten TTS 2 Mini, Nano and Pico and KittenTTS 0.8 do not; bracketed text is read aloud on them. Emotion support is early beta, a bias rather than a guarantee. |
| Plain (`plain`) | No inline tags | Default for Harmony Speech Engine (its API takes text, voice and generation options; no documented inline cue format) and for generic OpenAI-compatible speech endpoints whose payload exposes only `input` and `voice`. |
| ElevenLabs v3/v4 (`elevenlabs`) | Square-bracket audio tags in the same family, but a different vocabulary and behavior | Eligible for a later adapter. Only v3, v4 and v4 Turbo support audio tags; older models use request settings. |
| Chatterbox Turbo (`chatterbox_turbo`) | Inline square-bracket paralinguistic events such as `[laugh]`, `[sigh]`, `[gasp]` | Eligible for a later adapter. Turbo and Nano only; original and Multilingual models do not support these tags. It has no rich emotion vocabulary; `exaggeration` is a request parameter, not an inline tag. |

Future SSML targets get an SSML adapter only after confirming that the specific endpoint accepts SSML. Do not wrap arbitrary Fish cues in SSML and hope the server interprets them.

## Core design

### 1. Canonical contract

The canonical language is the Fish Audio tag superset already documented in `docs/fish_audio_emotion_tags.md`.

- Closed prompt vocabulary: the 49 emotions, six tone cues, eleven human-sound cues, five special cues and seven scoped tags.
- Optional finite intensity prefixes on emotions (`[very excited]`, `[slightly sad]`, and the other modifiers we publish in the prompt). The parser records the base tag and the intensity.
- No prompt invitation for open-ended free-form directions. The current `[tired, end of a long shift]` sentence in the block is removed so every prompted cue has a known meaning an adapter can map or drop. Fish still passes free-form brackets through unchanged for hand-written or legacy text.
- No S1 `(cue)` syntax in the canonical prompt. If it arrives from old history it stays plain text unless a Fish-specific cleanup handles it later.

### 2. Canonical parser

Add `core/voice_tags/` (name can be adjusted during implementation; the shape matters more than the directory name).

```
core/voice_tags/
    __init__.py          public parse/build/translate entry points
    canonical.py         vocabulary, intensity parsing, CanonicalSpeech AST
    registry.py          dialect id to adapter lookup
    adapters/
        base.py          SpeechTagAdapter and Translation types
        fish.py          identity plus scoped-tier filtering
        kitten.py        Kitten TTS 2 mapping
        plain.py         tag removal
```

`CanonicalSpeech` is parsed once from the cleaned message text, not once per candidate. It holds text, cue nodes, paired-span nodes and the original raw string. The parser must:

- Recognize exact Fish vocabulary entries case-insensitively, with whitespace normalized for matching.
- Recognize optional intensity prefixes around an emotion cue and preserve the base emotion plus intensity.
- Parse paired tags as spans, including nested text, and recover unbalanced opening or closing tags as plain text instead of leaking `<whisper>` into speech.
- Preserve unknown bracket text as literal text by default. The prompt no longer generates unbounded cues. For non-Fish targets, the adapter may choose to drop an unmatched bracket span that contains letters if it looks like an unmapped direction, while spans such as `section [3]` keep their words without brackets. Lock this policy with fixtures before shipping.
- Expose `plain_text()`, the tag-free rendering used for language detection, expression timelines and chunk eligibility. This replaces today's separate `clean_plain` guesswork.

Paired tags wrap text. A bracket cue sets state from its position until the next cue or the end of the sentence, matching the Fish reference. This lets an adapter move a mid-sentence emotion to the start of that sentence for engines that only accept leading tags.

### 3. Adapter API

```python
@dataclass(frozen=True)
class VoiceTagContext:
    engine_name: str
    model: str | None
    voice: str | None
    language: str | None
    emotion: str | None = None

@dataclass(frozen=True)
class Translation:
    text: str
    dropped: tuple[str, ...] = ()
    applied: tuple[str, ...] = ()
    # Optional for later request-level formats; empty in the first pass.
    request_options: Mapping[str, Any] = field(default_factory=dict)

class SpeechTagAdapter(Protocol):
    dialect: str
    def supports_any_tags(self, ctx: VoiceTagContext) -> bool: ...
    def translate(self, speech: CanonicalSpeech, ctx: VoiceTagContext) -> Translation: ...
```

Rules for every adapter:

- Never emit an unsupported marker. Drop the cue, keep the surrounding sentence, record the dropped name for debug logs.
- Never substitute a different emotion just because a tag name looks similar. Approximate mappings are explicit tables reviewed by listening, not fuzzy matching.
- Return target-native markup in `text`; the Vox plugin sends that text to the engine.
- `request_options` exists only so later engine adapters can expose a native request setting when a delivery effect cannot be expressed inline. It must never override explicit per-model, per-language or caller settings. The first phase uses inline text only.

### 4. Engine contract

Add one optional method to `VoxEngineBase`:

```python
def voice_tag_dialect(self) -> str | None:
    """Native inline tag dialect id, or None for plain text."""
    return None
```

The base class looks up the Core adapter by that id. An engine with model-dependent behavior returns the stable dialect id and the adapter checks `ctx.model`. No target engine ids, class names or plugin names belong in `VoxPlugin`; `VoxPlugin` only asks the candidate for a dialect and calls Core translation.

Resolution details:

- `ExternalVoxEngine` reports `"fish"` for the Fish protocol. Other current protocols report `None` and therefore get the plain adapter.
- The official `vox_kitten` extension reports `"kitten"` once its model actually supports Kitten TTS 2. This is one capability declaration in the existing engine extension, not a new plugin. Until that extension is updated, or on older models, it falls back to plain and strips tags safely.
- A future extension can return another known dialect id, or override translation only if it needs a format Core cannot own. Unknown dialect ids log one warning and use plain.
- Pass the model actually used for this call, not just the endpoint default: `engine_kwargs["model"]` when a language override or fallback chose one, otherwise the engine's active model. Today's scoped hook reads `active_model_id()`, which can miss a fallback model. Translation must be gated on the real request model.

### 5. Pipeline placement

Per candidate, inside the existing `_synthesize_raw` path in `plugins/vox_plugin/vox_plugin.py`:

1. `parse_facial_expressions` removes `[em_*]` first. Delivery tags and emotion-state tags stay separate features.
2. Clean emoji and symbols into canonical text while preserving canonical bracket and scoped markdown. Build `CanonicalSpeech` once.
3. Compute `clean_plain = canonical.plain_text()` for language detection, `_chunking_karada` and the expression timeline.
4. Select the actual engine for this call, including language override or fallback.
5. Resolve adapter from that candidate and build context with the actual model, voice and language.
6. Translate canonical speech into the candidate's native text.
7. Run the existing candidate-specific `preprocess_emotional_text` and facial-tag strip, then chunk and synthesize.

This placement matters: a primary Fish failure that falls back to Kitten must translate the same canonical message for Kitten, and a per-language override to Fish must get Fish tags even if the global engine is Kitten. Translation once at the top of `speak()` would be wrong.

Keep the existing sentence chunking. Kitten receives a leading emotion tag at each sentence; if real TTS parsing shows it only honors the first tag in one request, extend the chunk eligibility for that adapter rather than moving emotion between sentences in Core.

### 6. Prompt injection

Rename the internal helper and injection key to neutral names (`voice_delivery_tags_block` and `voice_delivery_tags`) while keeping the rendered heading `[Voice delivery tags]`. Update `_PLUGIN_CONTEXT_BLOCKS` and tests together.

Gate the block on whether any engine that can synthesize this reply has a tag-capable adapter. Check the active engine, configured fallback engines and engines named in language overrides, not only `ACTIVE_VOX_ENGINE`. If every possible target is plain, omit the block. This avoids asking the model to write tags that will always be discarded. If any target can use tags, inject the canonical Fish block once; plain candidates simply drop them.

The block wording changes from "Fish Audio text-to-speech is active" to a neutral explanation that delivery tags are active, the canonical syntax is Fish Audio's, and the selected speech engine translates them. It still lists the canonical vocabulary and still says a fresh cue belongs at the start of each sentence, at most one primary emotion per sentence and at most three cues per sentence.

Expose the scoped-tag line only when at least one possible target can map a scoped span. Fish S3 tiers and Kitten (for emphasis) qualify. Fish S2 tiers and plain targets do not.

Keep this as a static context injection, not a prompt instruction rule, so `tests/test_prompt_instruction_budget.py` and its exact-text fixtures remain untouched.

## Initial adapter mappings

### Fish

Identity for bracket cues. If the model supports scoped spans (`s3-pro`, `s3-pro-free`, `drama-3`), return the raw text unchanged. Otherwise unwrap disallowed scoped spans while keeping their inner text, and retain bracket cues so free-form Fish tags still work. Fish model gating moves out of `ExternalVoxEngine`'s old scoped hook into this adapter.

### Plain

Remove all canonical cues and scoped wrappers, keep the words, spaces and punctuation. Collapse whitespace introduced by removed leading cues. Return no markup.

### Kitten TTS 2

Gate on the Kitten TTS 2 model. For Mini, Nano, Pico and 0.8, use the plain adapter.

Emotions: each sentence gets at most one leading native emotion tag, chosen from its primary Fish emotion cue. The first emotion cue in the sentence wins; if a cue appears mid-sentence, move the native tag to the sentence start. Map the 49 Fish emotions into Kitten's ten recognition values with this draft partition, then tune by listening on Kitten TTS 2:

| Kitten tag | Fish emotions |
| --- | --- |
| `[joyful]` | happy, satisfied, delighted, proud, hopeful, optimistic |
| `[sad]` | sad, upset, depressed, unhappy, disappointed, regretful, guilty, pessimistic, lonely |
| `[angry]` | angry, frustrated, disgusted, jealous, envious |
| `[excited]` | excited, hysterical |
| `[nervous]` | nervous, scared, worried, embarrassed, anxious, uncertain, ashamed |
| `[contemplative]` | calm, relaxed, curious, doubtful, confused |
| `[stern]` | confident, sarcastic, disdainful, contemptuous, determined |
| `[surprised]` | surprised |
| `[tender]` | empathetic, moved, grateful, nostalgic, sympathetic, compassionate |
| `[mundane]` | indifferent, bored, resigned |

Tone cues (`[whispering]`, `[shouting]`, `[screaming]`, `[in a hurry tone]`, `[soft tone]`, `[emphasis]`) have no equivalent native tag and are dropped in this adapter. Do not turn volume or pace into an emotion tag.

Sonic cues map only where Kitten has the same event:

- `[laughing]` -> `<laugh>`
- `[chuckling]` -> `<giggle>`
- `[sobbing]`, `[crying loudly]` -> `<sob>`
- `[sighing]` -> `<sigh>`
- `[gasping]` -> `<gasp>`
- `[break]`, `[long-break]` -> `<pause>` (duration becomes unavailable)
- groaning, panting, yawning, snoring, clear throat and the three laughter-atmosphere cues are dropped

Scoped spans:

- `<emphasis>...</emphasis>` and `<stress>...</stress>` become `(((content)))` when the content is plain, on one line and at most 80 characters. Otherwise drop the emphasis and keep the content.
- `<whisper>`, `<soft>`, `<fast>`, `<slow>` and `<forceful>` unwrap and keep their content.
- Unbalanced tags are stripped without losing the wrapped words.

Intensity prefixes have no Kitten control and are dropped after choosing the mapped base emotion. Kitten's emotion support is experimental, so acceptance is "native markup is emitted as specified", not "the emotion is guaranteed". Kitten TTS 2 has no inline tag for whisper, rate or volume; do not fake them with punctuation.

### Later adapters

ElevenLabs v3/v4 and Chatterbox Turbo are separate adapters with their own reviewed tables and model gates. ElevenLabs needs Fish-to-native audio-tag mapping and scoped unpacks; Chatterbox needs sound-event mapping only, with no emotion-tag fiction. Do not add their rules to the canonical vocabulary until an adapter exists.

## Files and checks

Likely touched files for the Core phase:

- `core/voice_tags/*` new package
- `core/fish_voice_tags.py` becomes a compatibility import or moves into `core/voice_tags/canonical.py`
- `core/action_parser.py` injection hook
- `core/prompt_engine.py` context block entry
- `plugins/vox_base.py` dialect method and translation helper
- `plugins/vox_plugin/vox_plugin.py` per-candidate translation, plain-text detection and cleanup order
- `core/external_endpoints/bridges/vox_bridge.py` Fish dialect declaration and actual-model context
- `tests/test_fish_voice_tags.py` and new adapter/parser/fallback tests
- `docs/fish_audio_emotion_tags.md` and a new adapter reference doc

Acceptance tests:

1. Parser fixtures cover every listed Fish cue, scoped spans, intensity, unmatched tags, numeric brackets, unknown free-form brackets and punctuation preservation.
2. Fish regression: the rendered request text for Fish S2 and S3 matches today's output for the same messages; free-tier scoped tags are unwrapped; no Fish behavior changes while the core refactor lands.
3. Kitten fixtures: all 49 emotions produce one of the ten allowed leading tags; sound events produce only the ten native events; emphasis respects length and one-line limits; models without tag support get plain text.
4. Plain fixtures: no square-bracket cue or angle scoped tag reaches synthesis; words and punctuation remain.
5. Fallback test: primary Fish fails, fallback Kitten receives Kitten-native text translated from the same canonical message.
6. Language override test: global engine Kitten with a language override to Fish receives Fish markup for that language.
7. Chunking test: per-sentence Kitten emotion tags stay with their sentence when the streaming path splits it.
8. Prompt tests: canonical block appears for Fish and Kitten TTS 2, is absent when every possible engine is plain, keeps `[Voice delivery tags]`, and does not change prompt instruction budget fixtures.
9. Existing Fish tests, Vox plugin tests and prompt context tests pass. `test_active_vox_engine_default_is_kitten` remains the known pre-existing failure caused by the live database value.

Live verification is limited on this Windows B17 host because the upstream Kitten extension is Linux-packaged and is not installed here. Core and adapter tests can run here; a real Kitten TTS 2 evaluation needs the upstream Linux deployment or the hosted Kitten API. Fish live evaluation remains available here.

## Rollout

1. Core parser, adapter registry, Fish and plain adapters, neutral prompt block, per-candidate dispatch. This should be behavior-preserving on Fish and on plain engines.
2. Kitten TTS 2 adapter plus a declaration in the official `vox_kitten` extension. Generate a fixed phrase set covering all ten emotions, all mapped sounds and emphasis, then inspect and listen before calling the mapping stable.
3. Add ElevenLabs, Chatterbox or SSML adapters only when a real configured engine needs them. Each gets its own model gate, mapping table and fixture set.

## Risks and rules

- The 49-to-10 Kitten mapping is lossy and Kitten itself calls its emotion steering experimental. Treat the table as a draft, not a promise.
- Never leave Fish markup in text sent to a plain or Kitten model. Kitten can read unrecognized brackets aloud.
- Do not let adapter request options override user or per-model settings.
- Keep delivery cues separate from `[em_*]` facial expression tags and from the existing `emotion` argument.
- Pass the model actually selected for the request, especially on fallbacks, or scoped/native support can be decided from the wrong model.
- Unknown engines always degrade to plain text. A missing adapter must never block speech or leak markup.
